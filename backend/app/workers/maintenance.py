"""Retention maintenance for audit and authentication event tables."""

import argparse
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.audit import AuditEvent
from app.models.security import AuthEvent
from app.models.organization import Tenant
from app.models.sync import SyncOutbox

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


async def prune_events() -> dict[str, int]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=settings.audit_retention_days)
    async with SessionLocal() as db:
        counts = {}
        # ``sync_outbox.event_id`` deliberately protects audit events from
        # accidental deletion. Once the audit retention period has elapsed,
        # remove the dependent delivery record in the same transaction before
        # pruning its event. Clients must perform a fresh bootstrap if their
        # cursor predates the retention window.
        expired_audit_ids = select(AuditEvent.id).where(AuditEvent.created_at < cutoff)
        result = await db.execute(delete(SyncOutbox).where(SyncOutbox.event_id.in_(expired_audit_ids)))
        counts[SyncOutbox.__tablename__] = result.rowcount or 0
        for model in (AuditEvent, AuthEvent):
            result = await db.execute(delete(model).where(model.created_at < cutoff))
            counts[model.__tablename__] = result.rowcount or 0
        await db.commit()
        # Retire expired loyalty points on the same maintenance cadence so
        # configured expiry rules are actually enforced, not just stamped.
        from app.services.store import expire_loyalty_points_once
        counts["loyalty_expiry"] = await expire_loyalty_points_once(db)
        # Operational alerts (low stock, daily summary, credit reminders) ride
        # the same cycle; their own cooldowns decide what actually sends.
        tenant_ids = (await db.scalars(select(Tenant.id))).all()
        from app.services.alerts import run_all_alerts
        sent = {"low_stock": 0, "daily_summary": 0, "credit_reminder": 0}
        for tenant_id in tenant_ids:
            try:
                for kind, count in (await run_all_alerts(db, tenant_id)).items():
                    sent[kind] += count
            except Exception:
                # One tenant's misconfigured provider must not starve the rest.
                logger.exception("alert run failed for tenant %s", tenant_id)
        counts["alerts_sent"] = sent
        return counts


async def run() -> None:
    """Run retention pruning under a process supervisor.

    The prior ``--once`` mode is retained for cron and release jobs, but a
    deployed Compose stack must not silently omit data-retention maintenance.
    """
    logger.info("maintenance worker started")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_name in ("SIGINT", "SIGTERM"):
        try:
            import signal
            loop.add_signal_handler(getattr(signal, signal_name), stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    while not stop.is_set():
        try:
            counts = await prune_events()
            logger.info("maintenance completed: %s", counts)
        except Exception:  # pragma: no cover - supervisor retry path
            logger.exception("maintenance run failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.maintenance_interval_seconds)
        except asyncio.TimeoutError:
            pass
    logger.info("maintenance worker stopped")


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
