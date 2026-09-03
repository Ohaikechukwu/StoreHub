import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models
from app.models.base import Base
from app.models.organization import Tenant
from app.models.sync import SyncCommand, SyncConflict, SyncOutbox
from app.services.audit import audit
from app.services.sync import list_outbox, process_command

pytestmark = pytest.mark.integration


def postgres_url() -> str:
    return os.getenv("TEST_DATABASE_URL", "postgresql+asyncpg://superstore:superstore-local-only@localhost:5432/superstore")


@pytest_asyncio.fixture
async def postgres_session():
    if os.getenv("RUN_POSTGRES_TESTS") != "1":
        pytest.skip("set RUN_POSTGRES_TESTS=1 to run PostgreSQL integration tests")
    engine = create_async_engine(postgres_url())
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        yield session
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
    await engine.dispose()


@pytest.mark.asyncio
async def test_audit_event_is_published_to_cursor_outbox(postgres_session):
    tenant = Tenant(name="Sync Test", slug=f"sync-{uuid.uuid4().hex[:10]}")
    postgres_session.add(tenant)
    await postgres_session.flush()
    await audit(postgres_session, tenant.id, "test.created", "test", "1", {"ok": True}, "device-1")
    await postgres_session.commit()

    events, cursor, has_more = await list_outbox(postgres_session, tenant.id, None)
    assert len(events) == 1
    assert cursor
    assert has_more is False
    next_events, next_cursor, _ = await list_outbox(postgres_session, tenant.id, cursor)
    assert next_events == []
    assert next_cursor == cursor


@pytest.mark.asyncio
async def test_invalid_command_becomes_a_reviewable_conflict_without_blind_retries(postgres_session):
    tenant = Tenant(name="Conflict Test", slug=f"conflict-{uuid.uuid4().hex[:10]}")
    postgres_session.add(tenant)
    await postgres_session.flush()
    command = SyncCommand(tenant_id=tenant.id, command_id=f"cmd-{uuid.uuid4().hex}",
                          device_id="device-1", command_type="unsupported", payload={})
    postgres_session.add(command)
    await postgres_session.flush()

    status, result, error = await process_command(postgres_session, command)
    await postgres_session.commit()

    conflict = await postgres_session.scalar(select(SyncConflict).where(
        SyncConflict.command_id == command.id))
    assert status == "conflict"
    assert result is None
    assert error
    assert conflict is not None
    assert command.attempts == 1
    assert command.dead_lettered is False
