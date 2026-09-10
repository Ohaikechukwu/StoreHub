"""Retention must prune an audit event and its outbox dependency atomically."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - register all tables
from app.core.config import settings
from app.models.audit import AuditEvent
from app.models.base import Base
from app.models.organization import Tenant
from app.models.sync import SyncOutbox
from app.workers import maintenance


@pytest.mark.asyncio
async def test_prune_events_removes_expired_outbox_before_audit_event(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    old = datetime.now(timezone.utc) - timedelta(days=2)
    async with sessions() as db:
        tenant = Tenant(name="Retention", slug="retention")
        db.add(tenant)
        await db.flush()
        event = AuditEvent(
            tenant_id=tenant.id, action="retention.test", entity_type="test",
            entity_id="expired", created_at=old, updated_at=old,
        )
        db.add(event)
        await db.flush()
        db.add(SyncOutbox(
            tenant_id=tenant.id, event_id=event.id, action=event.action,
            entity_type=event.entity_type, entity_id=event.entity_id,
        ))
        await db.commit()

    monkeypatch.setattr(maintenance, "SessionLocal", sessions)
    monkeypatch.setattr(settings, "audit_retention_days", 1)
    counts = await maintenance.prune_events()
    assert counts["sync_outbox"] == 1
    assert counts["audit_events"] == 1

    async with sessions() as db:
        assert await db.scalar(select(func.count()).select_from(SyncOutbox)) == 0
        assert await db.scalar(select(func.count()).select_from(AuditEvent)) == 0
    await engine.dispose()
