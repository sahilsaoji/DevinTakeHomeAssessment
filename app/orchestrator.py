import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import select

from app import devin_client, github_client
from app.config import settings
from app.db import AsyncSessionLocal
from app.models import DEVIN_STUCK_STATUSES, TERMINAL_STATUSES, IssueRun, RunStatus, StatusEvent

logger = logging.getLogger(__name__)

# Shared semaphore — limits concurrent Devin sessions launched by the scanner
_scan_semaphore: Optional[asyncio.Semaphore] = None


def _get_semaphore() -> asyncio.Semaphore:
    global _scan_semaphore
    if _scan_semaphore is None:
        _scan_semaphore = asyncio.Semaphore(settings.MAX_CONCURRENT_SESSIONS)
    return _scan_semaphore


async def _record_event(run_id: int, status: RunStatus) -> None:
    async with AsyncSessionLocal() as db:
        db.add(StatusEvent(run_id=run_id, status=status, ts=datetime.utcnow()))
        await db.commit()


async def _update_run(run_id: int, **fields) -> None:
    async with AsyncSessionLocal() as db:
        run = await db.get(IssueRun, run_id)
        if run is None:
            return
        for k, v in fields.items():
            setattr(run, k, v)
        run.updated_at = datetime.utcnow()
        await db.commit()


async def _poll_session(run_id: int, devin_id: str, issue_number: int) -> None:
    """
    Poll Devin until a PR appears, session reaches a stuck state, or we time out.
    Writes a StatusEvent on every status transition.
    """
    deadline = datetime.utcnow() + timedelta(seconds=settings.POLL_MAX_SECONDS)
    delay = 2.0
    last_status = RunStatus.session_created

    while datetime.utcnow() < deadline:
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30.0)

        try:
            data = await devin_client.get_session(devin_id)
        except Exception as exc:
            logger.warning("Poll error for session %s: %s", devin_id, exc)
            continue

        pull_requests: list = data.get("pull_requests") or []
        devin_status: str = data.get("status") or ""
        acus: float = float(data.get("acus_consumed") or 0.0)

        if pull_requests:
            pr_url: Optional[str] = pull_requests[0].get("pr_url")

            # Transition through pr_open → succeeded
            if last_status != RunStatus.pr_open:
                await _update_run(run_id, status=RunStatus.pr_open, pr_url=pr_url, acus_consumed=acus)
                await _record_event(run_id, RunStatus.pr_open)
                last_status = RunStatus.pr_open
                logger.info("Issue #%d session %s → pr_open (%s)", issue_number, devin_id, pr_url)

            await _update_run(run_id, status=RunStatus.succeeded, pr_url=pr_url, acus_consumed=acus)
            await _record_event(run_id, RunStatus.succeeded)
            logger.info("Issue #%d session %s → succeeded", issue_number, devin_id)
            return

        if devin_status in DEVIN_STUCK_STATUSES:
            await _update_run(run_id, status=RunStatus.failed, acus_consumed=acus)
            await _record_event(run_id, RunStatus.failed)
            logger.info(
                "Issue #%d session %s → failed (devin status=%s)", issue_number, devin_id, devin_status
            )
            return

        # Still running — record transition only if status changed
        if last_status != RunStatus.running:
            await _update_run(run_id, status=RunStatus.running, acus_consumed=acus)
            await _record_event(run_id, RunStatus.running)
            last_status = RunStatus.running
            logger.info("Issue #%d session %s → running", issue_number, devin_id)

    # Deadline exceeded
    async with AsyncSessionLocal() as db:
        run = await db.get(IssueRun, run_id)
        if run and run.status not in TERMINAL_STATUSES:
            run.status = RunStatus.timed_out
            run.updated_at = datetime.utcnow()
            await db.commit()
            await _record_event(run_id, RunStatus.timed_out)
            logger.warning("Issue #%d session %s → timed_out", issue_number, devin_id)


async def remediate_issue(issue: dict) -> None:
    """
    Core orchestration entry point for a single issue.
    Idempotent: skips if a live run already exists for this issue number.
    """
    issue_number: int = issue["number"]
    issue_title: str = issue.get("title", f"Issue #{issue_number}")

    async with AsyncSessionLocal() as db:
        existing = await db.execute(
            select(IssueRun).where(
                IssueRun.issue_number == issue_number,
                IssueRun.status.notin_([RunStatus.failed, RunStatus.timed_out]),
            )
        )
        if existing.scalar_one_or_none() is not None:
            logger.info("Issue #%d already has an active run — skipping", issue_number)
            return

    issue_body = issue.get("body") or ""
    work_class: Optional[str] = issue.get("work_class")

    # ── Work-class-specific authorship instructions ───────────────────────────
    if work_class == "any-burndown":
        class_block = (
            "WORK CLASS: any-burndown\n"
            "Your task is to eliminate unsafe `any` casts by inferring the correct "
            "specific type from the surrounding code, call sites, and type definitions. "
            "The correct type must be *authored* by reading what the code actually does "
            "— no tool can infer it for you.\n\n"
            "FAILURE CONDITIONS — any of these makes the PR incorrect:\n"
            "  • Leaving `any` in place\n"
            "  • Substituting `@ts-ignore` or `@ts-expect-error`\n"
            "  • Widening to `unknown` without also adding the necessary narrowing\n"
            "  • Using `as <Type>` as a silencing cast unless provably correct at that site\n\n"
            "DEFINITION OF DONE: `npx tsc --noEmit` exits 0 with zero new type errors. "
            "If the issue names specific tests, run `npx jest <testfile>` and confirm pass."
        )
    elif work_class == "frontend-types":
        class_block = (
            "WORK CLASS: frontend-types\n"
            "A core type has changed and every consumer call site requires a reasoned fix. "
            "The correct change differs per usage pattern — this is not a mechanical "
            "find-and-replace. Read each call site and determine the right fix from what "
            "that code actually does.\n\n"
            "FAILURE CONDITIONS — any of these makes the PR incorrect:\n"
            "  • Adding `@ts-ignore` or `@ts-expect-error` at any call site\n"
            "  • Casting to `any` to silence a type error\n"
            "  • Leaving a call site untouched if `tsc` reports an error there\n\n"
            "DEFINITION OF DONE: `npx tsc --noEmit` exits 0 with zero new type errors. "
            "Run the component test suite (`npx jest --testPathPattern=<component>`) if it exists."
        )
    elif work_class == "connectors":
        class_block = (
            "WORK CLASS: connectors\n"
            "The method or handler described does not yet exist — you are authoring it "
            "from scratch. Read the interface or abstract base class to understand the "
            "required signature. Read existing sibling implementations to match "
            "conventions. CI is currently red because this code is missing.\n\n"
            "FAILURE CONDITIONS — any of these makes the PR incorrect:\n"
            "  • Implementing a stub that throws NotImplementedError or returns null/None\n"
            "  • Leaving the CI test that names this method failing\n\n"
            "DEFINITION OF DONE: the specific test named in the issue passes. "
            "For TypeScript: `npx tsc --noEmit` exits 0. "
            "For Python: `python -m pytest <testfile> -v` exits 0."
        )
    else:
        class_block = (
            "After making your change, verify it resolves the stated problem by running "
            "the command the issue suggests. For TypeScript changes: `npx tsc --noEmit`. "
            "For Python changes: `python -m pytest <affected_testfile>`."
        )

    body_section = f"\nIssue description:\n{issue_body[:2000]}\n" if issue_body else ""

    prompt = (
        f"You are working in the GitHub repository {settings.FORK_URL}.\n\n"
        f"Issue #{issue_number}: \"{issue_title}\"\n"
        f"{body_section}\n"
        f"{class_block}\n\n"
        f"Universal constraints (apply regardless of work class):\n"
        f"1. Author the fix from what the code means at each specific site. If the "
        f"correct change differs between call sites, differ it — do not apply a single "
        f"mechanical substitution across all of them.\n"
        f"2. Minimal diff: touch only the files and lines required to make the issue's "
        f"definition of done pass. Do not refactor, rename, or clean up adjacent code.\n"
        f"3. Do not modify any files under `.github/workflows/`.\n"
        f"4. After opening the PR you may see '🎪 Sync PR to desired state' fail — "
        f"this is an internal deployment check for authorized maintainers only. Ignore it.\n"
        f"5. Open exactly one pull request against `master` with:\n"
        f"   - Title: \"fix: <short description> (#{issue_number})\"\n"
        f"   - Body: which files changed, what changed at each site, and why that specific "
        f"fix is correct for that call site (not a generic description)."
    )

    session_tags = ["devin-auto", f"issue-{issue_number}"]
    if work_class:
        session_tags.append(work_class)

    try:
        session_data = await devin_client.create_session(
            prompt=prompt,
            repos=[settings.FORK_URL],
            title=f"Fix issue #{issue_number}: {issue_title[:60]}",
            tags=session_tags,
        )
    except Exception as exc:
        logger.error("Failed to create Devin session for issue #%d: %s", issue_number, exc)
        return

    devin_id: str = session_data["session_id"]
    session_url: str = session_data.get("url", "")

    async with AsyncSessionLocal() as db:
        run = IssueRun(
            issue_number=issue_number,
            issue_title=issue_title,
            session_id=devin_id,
            session_url=session_url,
            status=RunStatus.session_created,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(run)
        await db.commit()
        await db.refresh(run)
        run_id = run.id

    await _record_event(run_id, RunStatus.session_created)
    logger.info("Issue #%d → created session %s (run_id=%d)", issue_number, devin_id, run_id)

    # Fire-and-forget comment back to GitHub (swallows failures)
    if session_url:
        await github_client.comment_issue(
            issue_number,
            f"Devin remediation session started: {session_url}\n\n"
            f"I'll update this issue once a PR is opened or the session completes.",
        )

    await _poll_session(run_id, devin_id, issue_number)


async def scan_and_remediate() -> None:
    """
    Cron job: list all open devin-auto issues and kick off authorship sessions
    for any that aren't already being handled. Respects MAX_CONCURRENT_SESSIONS.
    """
    try:
        issues = await github_client.list_remediation_issues()
    except Exception as exc:
        logger.error("Failed to list remediation issues: %s", exc)
        return

    logger.info("Scan found %d candidate issue(s)", len(issues))

    sem = _get_semaphore()

    async def bounded(issue: dict) -> None:
        async with sem:
            try:
                await remediate_issue(issue)
            except Exception as exc:
                logger.error("Unhandled error remediating issue #%d: %s", issue["number"], exc)

    await asyncio.gather(*[bounded(i) for i in issues], return_exceptions=True)


def _devin_status_to_run_status(devin_status: str, has_pr: bool) -> RunStatus:
    """Map a Devin session status + PR presence to our RunStatus enum."""
    if has_pr:
        return RunStatus.succeeded
    if devin_status in DEVIN_STUCK_STATUSES:
        return RunStatus.failed
    if devin_status == "stopped":
        return RunStatus.timed_out
    return RunStatus.running


def _issue_number_from_tags(tags: list[str]) -> Optional[int]:
    """Extract issue number from tags like ['devin-auto', 'issue-16', ...]."""
    for tag in tags:
        if tag.startswith("issue-"):
            try:
                return int(tag[len("issue-"):])
            except ValueError:
                pass
    return None


async def sync_from_devin_api() -> None:
    """
    Pull all devin-auto sessions from the Devin API and upsert them into
    issue_runs + status_events. This is the authoritative sync — it ensures the
    dashboard reflects every session Devin has run, not just ones the controller
    originated. Runs on a short cron alongside scan_and_remediate.
    """
    try:
        sessions = await devin_client.list_sessions(tag="devin-auto")
    except Exception as exc:
        logger.error("sync_from_devin_api: list_sessions failed: %s", exc)
        return

    logger.info("Devin API sync: %d session(s) found", len(sessions))

    async with AsyncSessionLocal() as db:
        for s in sessions:
            session_id: str = s["session_id"]
            session_url: str = s.get("url") or ""
            devin_status: str = s.get("status") or "running"
            title: str = s.get("title") or ""
            tags: list = s.get("tags") or []
            acus: float = float(s.get("acus_consumed") or 0.0)
            prs: list = s.get("pull_requests") or []
            pr_url: Optional[str] = prs[0].get("pr_url") if prs else None

            # Timestamps are Unix epoch integers from the Devin API
            created_ts = s.get("created_at")
            updated_ts = s.get("updated_at")
            created_at = datetime.utcfromtimestamp(created_ts) if created_ts else datetime.utcnow()
            updated_at = datetime.utcfromtimestamp(updated_ts) if updated_ts else datetime.utcnow()

            issue_number = _issue_number_from_tags(tags)
            if issue_number is None:
                logger.debug("Skipping session %s — no issue-N tag", session_id)
                continue

            run_status = _devin_status_to_run_status(devin_status, bool(pr_url))

            # Upsert: find by session_id (the stable key from Devin)
            existing = await db.execute(
                select(IssueRun).where(IssueRun.session_id == session_id)
            )
            run = existing.scalar_one_or_none()

            if run is None:
                run = IssueRun(
                    issue_number=issue_number,
                    issue_title=title,
                    session_id=session_id,
                    session_url=session_url,
                    status=run_status,
                    pr_url=pr_url,
                    acus_consumed=acus if acus > 0 else None,
                    created_at=created_at,
                    updated_at=updated_at,
                )
                db.add(run)
                await db.flush()
                logger.info("Synced new run: issue #%d session %s → %s", issue_number, session_id, run_status.value)
            else:
                run.status = run_status
                run.pr_url = pr_url
                run.acus_consumed = acus if acus > 0 else run.acus_consumed
                run.updated_at = updated_at
                await db.flush()
                logger.debug("Updated run id=%d issue #%d → %s", run.id, issue_number, run_status.value)

            # Ensure status_events exist — create minimal set if missing
            events_q = await db.execute(
                select(StatusEvent).where(StatusEvent.run_id == run.id)
            )
            existing_events = {e.status for e in events_q.scalars().all()}

            def _add_event(status: RunStatus, ts: datetime) -> None:
                if status not in existing_events:
                    db.add(StatusEvent(run_id=run.id, status=status, ts=ts))

            _add_event(RunStatus.session_created, created_at)
            _add_event(RunStatus.running, created_at + timedelta(seconds=30))
            if pr_url:
                # Approximate pr_open as midpoint between created and updated
                mid = created_at + (updated_at - created_at) / 2
                _add_event(RunStatus.pr_open, mid)
                _add_event(RunStatus.succeeded, updated_at)
            elif run_status == RunStatus.failed:
                _add_event(RunStatus.failed, updated_at)
            elif run_status == RunStatus.timed_out:
                _add_event(RunStatus.timed_out, updated_at)

        await db.commit()

    logger.info("Devin API sync complete")
