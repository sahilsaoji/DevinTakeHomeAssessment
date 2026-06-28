"""
One-shot: pull all devin-auto sessions from the Devin API and upsert into
issue_runs + status_events. Run this after `docker compose up` to seed the DB
with real Devin data before the scheduler takes over.

Usage:
  DATABASE_URL=postgresql+asyncpg://devin:devin@localhost:5432/remediation \
    python scripts/sync_devin.py
"""

import asyncio
import logging
import sys

logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(levelname)s %(message)s")

# Ensure project root is on sys.path
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))


async def main() -> None:
    from app.orchestrator import sync_from_devin_api
    logging.getLogger().info("Starting Devin API sync …")
    await sync_from_devin_api()
    logging.getLogger().info("Done.")


if __name__ == "__main__":
    asyncio.run(main())
