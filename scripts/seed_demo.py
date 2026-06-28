#!/usr/bin/env python3
"""
seed_demo.py — Demo runner for the Devin Remediation Controller.

Modes:
  --mock            Simulate a full session lifecycle writing real rows to
                    Postgres. No Devin API calls. Populates the Superset
                    dashboard instantly.
  --live            Trigger a real Devin session against one labeled issue.
                    Requires DEVIN_API_KEY, GITHUB_TOKEN, GITHUB_REPO, FORK_URL.

Usage:
  # Quick dashboard demo (no credentials needed beyond DATABASE_URL):
  python scripts/seed_demo.py --mock

  # More runs for richer charts:
  python scripts/seed_demo.py --mock --count 30

  # Real end-to-end against a specific issue:
  python scripts/seed_demo.py --live --issue 42

  # Real end-to-end against the first labeled issue:
  python scripts/seed_demo.py --live
"""

import argparse
import asyncio
import os
import random
import sys
from datetime import datetime, timedelta
from typing import Optional

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from app.models import Base, IssueRun, RunStatus, StatusEvent

# ── helpers ──────────────────────────────────────────────────────────────────


def _make_engine(db_url: str):
    return create_async_engine(db_url, echo=False, pool_pre_ping=True)


def _make_session_factory(engine) -> sessionmaker:
    return sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


async def _ensure_tables(engine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


# ── mock mode ────────────────────────────────────────────────────────────────

MOCK_ISSUES = [
    "yaml.safe_load security fix in examples/utils.py",
    "Remove deprecated Celery beat options fallback",
    "Replace engine.execute() calls for SQLAlchemy 2.0",
    "Fix js-yaml DoS via package.json overrides",
    "Remove MD5 from HASH_ALGORITHM_FALLBACKS",
    "Change PickleKeyValueCodec default to JsonKeyValueCodec",
    "Pin flask>=3.0 and regenerate lockfile",
    "Dashboard charts fail to render with empty dataset",
    "SQL Lab autocomplete crashes on long queries",
    "Explore view throws 500 when metric is undefined",
    "Cache invalidation race condition on refresh",
    "Export to CSV drops timezone-aware timestamps",
    "Row-level security filter ignored on cached queries",
    "Alert emails missing chart thumbnails",
    "Database connection test hangs with no timeout",
    "Drill-down links broken after dashboard migration",
    "Annotation layer colors not persisted on save",
    "Async query results leak across users",
    "Filter box loses state on browser back",
    "LDAP login fails when group_search returns null",
]


def _assign_outcomes(count: int) -> list[RunStatus]:
    """
    Guarantee a realistic spread so every dashboard panel has data on first load:
    - ≥60% succeeded (produces pr_url and pr_open status_events → populates
      cumulative-PRs, time-to-PR, and ROI charts)
    - ≥2 failed, ≥1 timed_out (populates failure breakdown chart)
    """
    n_succeeded = max(int(count * 0.65), min(3, count))
    n_failed    = max(2, min(2, max(0, count - n_succeeded)))
    n_timedout  = max(1, min(1, max(0, count - n_succeeded - n_failed)))
    n_rest      = count - n_succeeded - n_failed - n_timedout

    minimum = (
        [RunStatus.succeeded] * n_succeeded
        + [RunStatus.failed]   * n_failed
        + [RunStatus.timed_out] * n_timedout
    )
    rest = random.choices(
        [RunStatus.succeeded, RunStatus.failed, RunStatus.timed_out],
        weights=[65, 25, 10],
        k=max(0, n_rest),
    )
    outcomes = minimum + rest
    random.shuffle(outcomes)
    return outcomes


def _spread_time(base: datetime, index: int, count: int) -> datetime:
    """Spread runs across the past 72 hours with slight jitter for realistic charts."""
    span_hours = 72.0
    spacing = span_hours / max(count, 1)
    hours_ago = index * spacing + random.uniform(0, spacing * 0.5)
    return base - timedelta(hours=hours_ago)


async def run_mock(db_url: str, count: int) -> None:
    engine = _make_engine(db_url)
    session_factory = _make_session_factory(engine)
    await _ensure_tables(engine)

    now = datetime.utcnow()
    outcomes = _assign_outcomes(count)
    print(f"Seeding {count} mock IssueRun(s) into {db_url!r} …\n")

    async with session_factory() as db:
        for i in range(count):
            issue_number = 100 + i
            title = MOCK_ISSUES[i % len(MOCK_ISSUES)]
            created = _spread_time(now, i, count)
            outcome = outcomes[i]

            acus = (
                round(random.uniform(0.5, 14.0), 3)
                if outcome != RunStatus.timed_out
                else None
            )
            pr_url = (
                f"https://github.com/sahilsaoji/superset/pull/{200 + i}"
                if outcome == RunStatus.succeeded
                else None
            )

            run = IssueRun(
                issue_number=issue_number,
                issue_title=title,
                session_id=f"devin-mock-{issue_number:04d}",
                session_url=f"https://app.devin.ai/sessions/mock-{issue_number:04d}",
                status=outcome,
                pr_url=pr_url,
                acus_consumed=acus,
                created_at=created,
                updated_at=created + timedelta(minutes=random.randint(3, 45)),
            )
            db.add(run)
            await db.flush()

            # Status event timeline — must include session_created + pr_open
            # for the median-time-to-PR chart to populate.
            offset = timedelta(0)
            events: list[tuple[RunStatus, timedelta]] = [
                (RunStatus.session_created, timedelta(0)),
                (RunStatus.running, timedelta(seconds=random.randint(5, 30))),
            ]
            if outcome == RunStatus.succeeded:
                events.append(
                    (RunStatus.pr_open, timedelta(minutes=random.randint(8, 45)))
                )
                events.append(
                    (RunStatus.succeeded, timedelta(minutes=random.randint(1, 5)))
                )
            elif outcome == RunStatus.failed:
                events.append(
                    (RunStatus.failed, timedelta(minutes=random.randint(5, 30)))
                )
            else:
                events.append((RunStatus.timed_out, timedelta(hours=1)))

            for status, delta in events:
                offset += delta
                db.add(StatusEvent(run_id=run.id, status=status, ts=created + offset))

            sym = "✓" if outcome == RunStatus.succeeded else ("✗" if outcome == RunStatus.failed else "⏱")
            print(f"  {sym}  #{issue_number:3d}  {outcome.value:<18}  acus={str(acus):<8}  {title[:52]}")

        await db.commit()

    await engine.dispose()

    succeeded = sum(1 for o in outcomes if o == RunStatus.succeeded)
    failed    = sum(1 for o in outcomes if o == RunStatus.failed)
    timedout  = sum(1 for o in outcomes if o == RunStatus.timed_out)
    print(
        f"\nDone. {count} runs written  "
        f"(✓ {succeeded} succeeded  ✗ {failed} failed  ⏱ {timedout} timed_out)\n"
        f"Open http://localhost:8088 → admin / admin → "
        f"Dashboards → Devin Remediation — Leadership Dashboard"
    )


# ── live mode ────────────────────────────────────────────────────────────────


async def run_live(db_url: str, issue_number: Optional[int]) -> None:
    os.environ["DATABASE_URL"] = db_url

    from app.github_client import list_remediation_issues
    from app.orchestrator import remediate_issue

    engine = _make_engine(db_url)
    await _ensure_tables(engine)
    await engine.dispose()

    if issue_number is not None:
        issue = {"number": issue_number, "title": f"Issue #{issue_number}", "url": "", "body": ""}
        print(f"Running live remediation for issue #{issue_number} …")
    else:
        print("Fetching labeled issues from GitHub …")
        issues = await list_remediation_issues()
        if not issues:
            print("No open issues labeled 'devin-auto' found. Exiting.")
            return
        raw = issues[0]
        issue = {
            "number": raw["number"],
            "title": raw.get("title", f"Issue #{raw['number']}"),
            "url": raw.get("html_url", ""),
            "body": raw.get("body") or "",
        }
        print(f"Using issue #{issue['number']}: {issue['title']}")

    print("\nStarting orchestration (polls until PR appears or timeout)…")
    await remediate_issue(issue)
    print("\nRemediation complete. Check Postgres / Superset for results.")


# ── entry point ───────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed or trigger Devin remediation demo.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--mock", action="store_true", help="Simulate runs without hitting Devin API")
    mode.add_argument("--live", action="store_true", help="Trigger a real Devin session")
    parser.add_argument(
        "--count", type=int, default=20,
        help="(--mock only) number of simulated runs (default 20, min 6 for guaranteed variety)",
    )
    parser.add_argument(
        "--issue", type=int, default=None,
        help="(--live only) GitHub issue number to remediate",
    )
    parser.add_argument(
        "--db-url",
        default=os.environ.get(
            "DATABASE_URL", "postgresql+asyncpg://devin:devin@localhost:5432/remediation"
        ),
        help="Async SQLAlchemy DB URL (defaults to DATABASE_URL env var)",
    )
    args = parser.parse_args()

    if args.mock:
        asyncio.run(run_mock(args.db_url, args.count))
    else:
        asyncio.run(run_live(args.db_url, args.issue))


if __name__ == "__main__":
    main()
