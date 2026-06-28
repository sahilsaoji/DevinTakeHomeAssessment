from typing import Any

import httpx

from app.config import settings


class DevinAPIError(Exception):
    """Raised when the Devin API returns a non-2xx response."""


def _base_url() -> str:
    return f"https://api.devin.ai/v3/organizations/{settings.DEVIN_ORG_ID}"


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.DEVIN_API_KEY}"}


async def create_session(
    prompt: str,
    repos: list[str],
    title: str,
    tags: list[str],
) -> dict[str, Any]:
    """
    Create a Devin session. Returns the full response dict including
    session_id and url.
    """
    payload = {
        "prompt": prompt,
        "repos": repos,
        "title": title,
        "tags": tags,
        "idempotent": True,
    }
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            f"{_base_url()}/sessions",
            headers=_auth_headers(),
            json=payload,
        )
    if not response.is_success:
        raise DevinAPIError(
            f"create_session failed [{response.status_code}]: {response.text}"
        )
    return response.json()


async def get_session(devin_id: str) -> dict[str, Any]:
    """
    Fetch current state of a Devin session by its session_id (devin- prefixed).
    Returns the full response dict including status, pull_requests, acus_consumed.
    """
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            f"{_base_url()}/sessions/{devin_id}",
            headers=_auth_headers(),
        )
    if not response.is_success:
        raise DevinAPIError(
            f"get_session failed [{response.status_code}]: {response.text}"
        )
    return response.json()


async def list_sessions(tag: str = "devin-auto", limit: int = 100) -> list[dict[str, Any]]:
    """
    List all sessions tagged with `tag`, handling cursor-based pagination.
    Returns a flat list of session dicts.
    """
    results: list[dict[str, Any]] = []
    cursor: str | None = None

    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            params: dict[str, Any] = {"tags": tag, "limit": min(limit, 100)}
            if cursor:
                params["cursor"] = cursor
            response = await client.get(
                f"{_base_url()}/sessions",
                headers=_auth_headers(),
                params=params,
            )
            if not response.is_success:
                raise DevinAPIError(
                    f"list_sessions failed [{response.status_code}]: {response.text}"
                )
            body = response.json()
            results.extend(body.get("items") or [])
            if not body.get("has_next_page"):
                break
            cursor = body.get("end_cursor")

    return results


# If USE_DEVIN_STUB=true, replace the real functions above with stub versions
# at module load time. All callers use `devin_client.create_session(...)` etc.,
# so they automatically get the stub with zero other changes.
if settings.USE_DEVIN_STUB:
    from app import devin_stub as _stub  # noqa: E402
    create_session = _stub.create_session
    get_session = _stub.get_session
    list_sessions = _stub.list_sessions
