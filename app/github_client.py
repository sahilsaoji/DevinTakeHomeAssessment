import logging
from typing import Any, Optional

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"
REMEDIATION_LABEL = "devin-auto"

# The three authorship work-class labels that devin-auto issues carry.
WORK_CLASS_LABELS = {"any-burndown", "frontend-types", "connectors"}


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _extract_work_class(issue: dict[str, Any]) -> Optional[str]:
    """Return the first matching work-class label on an issue, or None."""
    label_names = {l["name"] for l in (issue.get("labels") or [])}
    for cls in WORK_CLASS_LABELS:
        if cls in label_names:
            return cls
    return None


async def list_remediation_issues() -> list[dict[str, Any]]:
    """Return all open issues in GITHUB_REPO labeled devin-auto."""
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            f"{GITHUB_API}/repos/{settings.GITHUB_REPO}/issues",
            headers=_headers(),
            params={"labels": REMEDIATION_LABEL, "state": "open", "per_page": 100},
        )
    response.raise_for_status()
    issues = response.json()
    # Attach parsed work_class so orchestrator doesn't need to re-parse labels
    for issue in issues:
        issue["work_class"] = _extract_work_class(issue)
    return issues


async def comment_issue(number: int, body: str) -> None:
    """Post a comment on a GitHub issue. Logs and swallows failures."""
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                f"{GITHUB_API}/repos/{settings.GITHUB_REPO}/issues/{number}/comments",
                headers=_headers(),
                json={"body": body},
            )
        response.raise_for_status()
    except Exception as exc:
        logger.warning("Failed to comment on issue #%d: %s", number, exc)


def parse_issue_event(payload: dict[str, Any]) -> Optional[dict[str, Any]]:
    """
    Parse a GitHub webhook payload for an 'issues' event.
    Returns a normalized issue dict when an issue is labeled with the
    remediation label; otherwise returns None.
    """
    action = payload.get("action")
    label_name = (payload.get("label") or {}).get("name", "")
    issue = payload.get("issue")

    if action == "labeled" and label_name == REMEDIATION_LABEL and issue:
        return {
            "number": issue["number"],
            "title": issue.get("title", f"Issue #{issue['number']}"),
            "url": issue.get("html_url", ""),
            "body": issue.get("body") or "",
            "labels": issue.get("labels") or [],
            "work_class": _extract_work_class(issue),
        }
    return None
