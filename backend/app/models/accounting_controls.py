"""Apply fiscal-date controls to journals from EVERY operational posting service."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import event, select

from app.models.accounting import FiscalPeriod, JournalEntry
from app.models.base import Base


@event.listens_for(JournalEntry, "before_insert")
def enforce_journal_period(_mapper, connection, entry):
    if entry.entry_date is None:
        settings = Base.metadata.tables.get("tenant_settings")
        zone = "UTC"
        if settings is not None and "timezone" in settings.c:
            zone = (
                connection.execute(
                    select(settings.c.timezone).where(settings.c.tenant_id == entry.tenant_id)
                ).scalar()
                or "UTC"
            )
        try:
            entry.entry_date = datetime.now(ZoneInfo(zone)).date()
        except ZoneInfoNotFoundError:
            entry.entry_date = datetime.now(timezone.utc).date()
    periods = FiscalPeriod.__table__
    row = (
        connection.execute(
            select(periods)
            .where(
                periods.c.tenant_id == entry.tenant_id,
                periods.c.starts_on <= entry.entry_date,
                periods.c.ends_on >= entry.entry_date,
            )
            .with_for_update()
        )
        .mappings()
        .first()
    )
    if row:
        if row["status"] != "open":
            raise ValueError("accounting period is closed for the transaction date")
        if entry.period_id is not None and entry.period_id != row["id"]:
            raise ValueError("journal period does not cover the transaction date")
        entry.period_id = row["id"]
    elif connection.execute(
        select(periods.c.id).where(periods.c.tenant_id == entry.tenant_id).limit(1)
    ).first():
        raise ValueError("create an open fiscal period covering the transaction date")
    if entry.posted is not False and entry.posted_at is None:
        entry.posted_at = datetime.now(timezone.utc)
