import hashlib
import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from app.any_burndown_scanner import scan_and_file_any_burndown
from app.config import settings
from app.db import create_tables
from app.github_client import parse_issue_event
from app.orchestrator import remediate_issue, scan_and_remediate
from app.scheduler import setup_scheduler, shutdown_scheduler
from app.schemas import HealthResponse, WebhookResponse

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s — %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await create_tables()
    setup_scheduler()
    logger.info("Devin Remediation Controller started")
    yield
    shutdown_scheduler()
    logger.info("Devin Remediation Controller stopped")


app = FastAPI(
    title="Devin Remediation Controller",
    description="Orchestrates Devin AI sessions to remediate GitHub issues.",
    version="1.0.0",
    lifespan=lifespan,
)


def _verify_signature(payload: bytes, signature: str) -> bool:
    if not settings.WEBHOOK_SECRET:
        return True
    mac = hmac.new(settings.WEBHOOK_SECRET.encode(), payload, hashlib.sha256)
    expected = f"sha256={mac.hexdigest()}"
    return hmac.compare_digest(expected, signature)


@app.post("/webhook/github", response_model=WebhookResponse)
async def github_webhook(request: Request, background_tasks: BackgroundTasks):
    payload_bytes = await request.body()
    signature = request.headers.get("X-Hub-Signature-256", "")

    if settings.WEBHOOK_SECRET and not _verify_signature(payload_bytes, signature):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    event_type = request.headers.get("X-GitHub-Event", "")
    if event_type != "issues":
        return WebhookResponse(status="ignored", reason=f"event type '{event_type}' not handled")

    try:
        payload = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    issue = parse_issue_event(payload)
    if issue is None:
        return WebhookResponse(status="ignored", reason="not a qualifying labeled event")

    background_tasks.add_task(remediate_issue, issue)
    logger.info("Webhook: queued remediation for issue #%d", issue["number"])
    return WebhookResponse(status="accepted", issue_number=issue["number"])


@app.post("/scan")
async def trigger_scan(background_tasks: BackgroundTasks):
    """Manually trigger an immediate scan of labeled issues — same as the cron job."""
    background_tasks.add_task(scan_and_remediate)
    logger.info("Manual scan triggered via /scan endpoint")
    return {"status": "scan started"}


@app.post("/trigger/any-burndown-scan")
async def trigger_any_burndown_scan(
    request: Request,
    background_tasks: BackgroundTasks,
    max_issues: int = 5,
):
    """
    Manually trigger the any-burndown scanner. Finds `as any` casts in the fork,
    files up to max_issues new devin-auto + any-burndown issues, then
    scan_and_remediate picks them up on its next interval.

    Protected by the same WEBHOOK_SECRET used for GitHub webhooks.
    Pass it as:  Authorization: Bearer <WEBHOOK_SECRET>
    """
    if settings.WEBHOOK_SECRET:
        auth = request.headers.get("Authorization", "")
        if auth != f"Bearer {settings.WEBHOOK_SECRET}":
            raise HTTPException(status_code=401, detail="Invalid token")

    background_tasks.add_task(scan_and_file_any_burndown, max_issues)
    logger.info("any-burndown scan triggered manually (max_issues=%d)", max_issues)
    return {"status": "scan queued", "max_issues": max_issues}


@app.get("/health", response_model=HealthResponse)
async def health():
    return HealthResponse(status="ok")


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled exception: %s", exc)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})
