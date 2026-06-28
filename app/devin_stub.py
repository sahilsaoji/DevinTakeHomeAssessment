"""
Stub Devin client — same async interface as devin_client, zero ACU cost.

Simulates the v3 session lifecycle:
  create_session  → returns immediately with a fake session_id
  get_session     → first two calls return status=running, no PR
                    third call returns a fake PR URL (session "succeeded")
  list_sessions   → returns the sessions created in this process lifetime

Swap in via USE_DEVIN_STUB=true in .env. The real client is restored by
removing that variable — no other code changes needed.
"""

import time
import uuid
from typing import Any

# In-memory store: session_id → {call_count, session_data}
_sessions: dict[str, dict[str, Any]] = {}


async def create_session(
    prompt: str,
    repos: list[str],
    title: str,
    tags: list[str],
) -> dict[str, Any]:
    session_id = f"stub-{uuid.uuid4().hex[:12]}"
    issue_tag = next((t for t in tags if t.startswith("issue-")), "issue-0")
    issue_num = issue_tag.split("-", 1)[1]
    _sessions[session_id] = {
        "session_id": session_id,
        "url": f"https://stub.devin.ai/sessions/{session_id}",
        "status": "running",
        "title": title,
        "tags": tags,
        "acus_consumed": 0.0,
        "pull_requests": [],
        "created_at": int(time.time()),
        "updated_at": int(time.time()),
        "_call_count": 0,
        "_issue_num": issue_num,
    }
    return {"session_id": session_id, "url": _sessions[session_id]["url"]}


async def get_session(devin_id: str) -> dict[str, Any]:
    s = _sessions.get(devin_id)
    if s is None:
        # Unknown session — return a benign running state
        return {"status": "running", "pull_requests": [], "acus_consumed": 0.0}

    s["_call_count"] += 1
    s["updated_at"] = int(time.time())

    # After 3 polls, surface a fake PR (simulates ~60 s at default backoff)
    if s["_call_count"] >= 3:
        issue_num = s["_issue_num"]
        pr_url = f"https://github.com/stub/superset/pull/{issue_num}"
        s["status"] = "running"
        s["pull_requests"] = [{"pr_url": pr_url, "pr_state": "open"}]
        s["acus_consumed"] = 2.5

    return {
        "status": s["status"],
        "pull_requests": s["pull_requests"],
        "acus_consumed": s["acus_consumed"],
    }


async def list_sessions(tag: str = "devin-auto", limit: int = 100) -> list[dict[str, Any]]:
    return [
        s for s in _sessions.values()
        if tag in s.get("tags", [])
    ][:limit]
