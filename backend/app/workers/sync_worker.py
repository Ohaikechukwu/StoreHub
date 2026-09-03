"""Retry worker for deferred offline synchronization commands.

Run once:
    python -m app.workers.sync_worker --once

Run continuously under a process supervisor:
    python -m app.workers.sync_worker
"""

import argparse
import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import or_, select

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.sync import SyncCommand
from app.services.pos import close_due_cash_sessions
from app.services.sync import process_command

logger = logging.getLogger(__name__)


async def process_due_commands() -> int:
    now = datetime.now(timezone.utc)
    async with SessionLocal() as db:
        query = select(SyncCommand).where(
            SyncCommand.status.in_(["pending", "retrying"]),
            SyncCommand.dead_lettered.is_(False),
            or_(SyncCommand.next_retry_at.is_(None), SyncCommand.next_retry_at <= now),
        ).order_by(SyncCommand.created_at).limit(settings.sync_worker_batch_size).with_for_update(skip_locked=True)
        commands = (await db.scalars(query)).all()
        processed = 0
        for command in commands:
            status, _, error = await process_command(db, command)
            processed += 1
            if error:
                logger.warning("sync command %s moved to %s: %s",
                               command.command_id, status, error)
            else:
                logger.info("sync command %s accepted", command.command_id)
        await db.commit()
        return processed


async def close_due_terminal_sessions() -> int:
    """Release sessions whose cashier-selected work period has elapsed."""
    async with SessionLocal() as db:
        closed = await close_due_cash_sessions(db)
        await db.commit()
        if closed:
            logger.info("automatically closed %s elapsed POS work period(s)", closed)
        return closed


async def run_worker() -> None:
    logger.info("sync worker started")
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
            await process_due_commands()
            await close_due_terminal_sessions()
        except Exception:
            logger.exception("sync worker batch failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.sync_worker_interval_seconds)
        except asyncio.TimeoutError:
            pass
    logger.info("sync worker stopped")


def main() -> None:
    parser = argparse.ArgumentParser(description="Superstore Health Suite sync retry worker")
    parser.add_argument("--once", action="store_true", help="process one due-command batch and exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.once:
        processed = asyncio.run(process_due_commands())
        closed = asyncio.run(close_due_terminal_sessions())
        print({"sync_commands_processed": processed, "terminal_sessions_auto_closed": closed})
    else:
        asyncio.run(run_worker())


if __name__ == "__main__":
    main()
