"""Retention maintenance for audit and authentication event tables."""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.audit import AuditEvent
from app.models.security import AuthEvent, ClinicalAccessEvent


async def prune_events() -> dict[str, int]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.audit_retention_days)
    async with SessionLocal() as db:
        counts = {}
        for model in (AuditEvent, AuthEvent, ClinicalAccessEvent):
            result = await db.execute(delete(model).where(model.created_at < cutoff))
            counts[model.__tablename__] = result.rowcount or 0
        await db.commit()
        return counts


async def run() -> None:
    """Run retention pruning under a process supervisor.

    The prior ``--once`` mode is retained for cron and release jobs, but a
    deployed Compose stack must not silently omit data-retention maintenance.
    """
    while True:
        try:
            counts = await prune_events()
            print({"maintenance": "completed", **counts})
        except Exception as error:  # pragma: no cover - supervisor retry path
            print({"maintenance": "failed", "error": str(error)})
        await asyncio.sleep(settings.maintenance_interval_seconds)


def main() -> None:
    parser = argparse.ArgumentParser(description="Superstore Health Suite maintenance worker")
    parser.add_argument("--once", action="store_true", help="run maintenance once")
    args = parser.parse_args()
    if args.once:
        print(asyncio.run(prune_events()))
    else:
        asyncio.run(run())


if __name__ == "__main__":
    main()
