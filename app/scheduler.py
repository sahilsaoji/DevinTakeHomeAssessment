import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.config import settings

logger = logging.getLogger(__name__)

_scheduler = AsyncIOScheduler(timezone="UTC")


def setup_scheduler() -> None:
    from app.orchestrator import scan_and_remediate, sync_from_devin_api
    from app.any_burndown_scanner import scan_and_file_any_burndown

    _scheduler.add_job(
        scan_and_remediate,
        trigger="interval",
        minutes=settings.SCAN_INTERVAL_MINUTES,
        id="scan_and_remediate",
        replace_existing=True,
        max_instances=1,
    )
    _scheduler.add_job(
        sync_from_devin_api,
        trigger="interval",
        minutes=2,
        id="sync_from_devin_api",
        replace_existing=True,
        max_instances=1,
    )
    # Nightly any-burndown scan: finds `as any` casts in the fork via GitHub
    # code search, files devin-auto + any-burndown issues (up to 5 per run).
    # scan_and_remediate picks them up on its next interval automatically.
    _scheduler.add_job(
        scan_and_file_any_burndown,
        trigger="cron",
        hour=settings.ANY_BURNDOWN_SCAN_HOUR,
        minute=0,
        timezone="UTC",
        id="any_burndown_nightly_scan",
        replace_existing=True,
        max_instances=1,
    )
    _scheduler.start()
    logger.info(
        "Scheduler started — remediation scan every %d min, Devin sync every 2 min, "
        "any-burndown nightly at %02d:00 UTC",
        settings.SCAN_INTERVAL_MINUTES,
        settings.ANY_BURNDOWN_SCAN_HOUR,
    )


def shutdown_scheduler() -> None:
    if _scheduler.running:
        _scheduler.shutdown(wait=False)
        logger.info("Scheduler stopped")
