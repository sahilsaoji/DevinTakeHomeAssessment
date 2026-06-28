"""
any-burndown scanner: finds `as any` casts in the fork via GitHub code search,
deduplicates against existing issues, and files new devin-auto + any-burndown
issues (up to MAX_PER_RUN per invocation).

The existing scan_and_remediate cron picks up the filed issues and creates
Devin sessions automatically — no additional wiring needed.
"""

import logging
from typing import Optional

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"
MAX_PER_RUN = 5  # issues filed per scan run — keeps the queue manageable

# Patterns to exclude: test files, mocks, type definition files, fixtures
EXCLUDE_PATH_FRAGMENTS = [
    "/test/", "/tests/", "/__tests__/", ".test.", ".spec.",
    "/fixtures/", "/mocks/", "/stubs/", ".d.ts",
]


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _text_match_headers() -> dict[str, str]:
    return {
        **_headers(),
        "Accept": "application/vnd.github.text-match+json",
    }


def _is_excluded(path: str) -> bool:
    p = path.lower()
    return any(frag in p for frag in EXCLUDE_PATH_FRAGMENTS)


async def _search_as_any_candidates() -> list[dict]:
    """
    Returns GitHub code search results for `as any` in TypeScript files
    in the fork. Each item has path, html_url, and text_matches.
    """
    owner, repo = settings.GITHUB_REPO.split("/", 1)
    query = f"as any language:TypeScript repo:{owner}/{repo}"
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(
            f"{GITHUB_API}/search/code",
            headers=_text_match_headers(),
            params={"q": query, "per_page": 50},
        )
    if not resp.is_success:
        logger.error("Code search failed [%d]: %s", resp.status_code, resp.text)
        return []
    return resp.json().get("items", [])


async def _existing_any_burndown_paths() -> set[str]:
    """
    Returns file paths already mentioned in open or closed any-burndown issues,
    so we don't re-file the same file twice.
    """
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(
            f"{GITHUB_API}/repos/{settings.GITHUB_REPO}/issues",
            headers=_headers(),
            params={
                "labels": "any-burndown",
                "state": "all",
                "per_page": 100,
            },
        )
    if not resp.is_success:
        logger.error("Failed to list existing any-burndown issues: %s", resp.text)
        return set()

    paths: set[str] = set()
    for issue in resp.json():
        title: str = issue.get("title", "")
        body: str = issue.get("body", "") or ""
        # Extract backtick-quoted paths from title and body
        for text in (title, body):
            for part in text.split("`"):
                if part.startswith("src/") or part.endswith(".tsx") or part.endswith(".ts"):
                    paths.add(part.strip())
    return paths


async def _file_issue(path: str, html_url: str, fragment: str) -> Optional[int]:
    """Files a single any-burndown issue. Returns the new issue number or None."""
    owner, repo_name = settings.GITHUB_REPO.split("/", 1)
    title = f"[any-burndown] Remove unsafe `as any` cast in `{path}`"
    body = (
        f"## Location\n\n"
        f"File: `{path}`  \n"
        f"[View on GitHub]({html_url})\n\n"
        f"## The cast\n\n"
        f"```typescript\n{fragment.strip()}\n```\n\n"
        f"## What to do\n\n"
        f"Replace `as any` with the correct TypeScript type, inferred from:\n"
        f"- The declared or inferred type of the value at this call site\n"
        f"- What properties or methods are accessed on it immediately after the cast\n\n"
        f"**Do not substitute** `@ts-ignore`, `@ts-expect-error`, `unknown` without "
        f"a narrowing check, or a different `as <Type>` cast unless it is provably "
        f"correct at this specific site.\n\n"
        f"## Definition of done\n\n"
        f"`npx tsc --noEmit` exits 0 with zero new type errors introduced by this change.  \n"
        f"If tests exist for this file, run `npx jest --testPathPattern={path}` and confirm pass."
    )

    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(
            f"{GITHUB_API}/repos/{settings.GITHUB_REPO}/issues",
            headers=_headers(),
            json={
                "title": title,
                "body": body,
                "labels": ["devin-auto", "any-burndown"],
            },
        )
    if not resp.is_success:
        logger.error("Failed to file issue for %s [%d]: %s", path, resp.status_code, resp.text)
        return None

    number = resp.json()["number"]
    logger.info("Filed any-burndown issue #%d for %s", number, path)
    return number


async def scan_and_file_any_burndown(max_issues: int = MAX_PER_RUN) -> int:
    """
    Full scan-and-file run. Returns number of issues filed.
    Safe to call at any time — deduplicates against existing issues.
    """
    logger.info("any-burndown scan starting (max_issues=%d)", max_issues)

    candidates = await _search_as_any_candidates()
    if not candidates:
        logger.info("any-burndown scan: no candidates found")
        return 0

    existing_paths = await _existing_any_burndown_paths()
    logger.info(
        "any-burndown scan: %d candidates, %d paths already have issues",
        len(candidates), len(existing_paths),
    )

    filed = 0
    for item in candidates:
        if filed >= max_issues:
            break

        path: str = item.get("path", "")
        html_url: str = item.get("html_url", "")

        if _is_excluded(path):
            continue
        if path in existing_paths:
            continue

        # Extract the matching fragment for the issue body
        text_matches: list = item.get("text_matches") or []
        fragment = text_matches[0].get("fragment", "…") if text_matches else "…"

        issue_number = await _file_issue(path, html_url, fragment)
        if issue_number is not None:
            existing_paths.add(path)  # prevent double-filing in same run
            filed += 1

    logger.info("any-burndown scan complete — filed %d issue(s)", filed)
    return filed
