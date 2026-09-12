import os
import asyncio
import base64
import importlib.util
import json
import uuid
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - register every mapped table
from app.models.base import Base
from app.models.organization import Tenant
from app.models.sync import SyncCommand, SyncConflict
from app.services.audit import audit
from app.services.sync import list_outbox, process_command
from postgres_safety import postgres_test_url

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def postgres_session():
    if os.getenv("RUN_POSTGRES_TESTS") != "1":
        pytest.skip("set RUN_POSTGRES_TESTS=1 to run PostgreSQL integration tests")
    url = postgres_test_url()
    schema = f"test_sync_{uuid.uuid4().hex}"
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        async with sessions() as session:
            yield session
    finally:
        await engine.dispose()
        # Only the randomly named schema created by this fixture is removed.
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        await admin.dispose()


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


@pytest.mark.asyncio
async def test_late_commit_is_delivered_after_a_cursor_has_advanced(postgres_session):
    db = postgres_session
    tenant = Tenant(name="Late commit", slug=f"late-{uuid.uuid4().hex}")
    db.add(tenant)
    await db.commit()
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    async with sessions() as older:
        # PostgreSQL now() uses transaction start time. This transaction
        # predates the publication the client will see first.
        await older.execute(text("SELECT 1"))
        await audit(db, tenant.id, "first", "test", "1", {}, None)
        await db.commit()
        first, cursor, _ = await list_outbox(db, tenant.id, None)
        assert [event.action for event in first] == ["first"]
        await audit(older, tenant.id, "late", "test", "2", {}, None)
        await older.commit()
        events, next_cursor, _ = await list_outbox(db, tenant.id, cursor)
        assert [event.action for event in events] == ["late"]
        assert events[0].created_at < first[0].created_at
        assert next_cursor != cursor


@pytest.mark.asyncio
async def test_publishers_cannot_commit_past_an_uncommitted_position(postgres_session):
    db = postgres_session
    tenant = Tenant(name="Concurrent", slug=f"concurrent-{uuid.uuid4().hex}")
    db.add(tenant)
    await db.commit()
    sessions = async_sessionmaker(db.bind, expire_on_commit=False)
    async with sessions() as first:
        await audit(first, tenant.id, "first", "test", "1", {}, None)
        await first.flush()
        started = asyncio.Event()

        async def publish_second():
            async with sessions() as second:
                started.set()
                await audit(second, tenant.id, "second", "test", "2", {}, None)
                await second.commit()

        pending = asyncio.create_task(publish_second())
        try:
            await started.wait()
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(pending), timeout=0.25)
            assert (await list_outbox(db, tenant.id, None))[0] == []
            await first.commit()
            await asyncio.wait_for(pending, timeout=10)
            events, cursor, has_more = await list_outbox(db, tenant.id, None, limit=1)
            assert [event.action for event in events] == ["first"] and has_more
            events, _, has_more = await list_outbox(db, tenant.id, cursor, limit=1)
            assert [event.action for event in events] == ["second"] and not has_more
        finally:
            if not pending.done():
                pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_legacy_cursor_replays_history_once_and_cannot_cross_tenants(postgres_session):
    db = postgres_session
    tenant = Tenant(name="Cursor upgrade", slug=f"cursor-{uuid.uuid4().hex}")
    db.add(tenant)
    await db.commit()
    await audit(db, tenant.id, "kept", "test", "1", {}, None)
    await db.commit()
    events, _, _ = await list_outbox(db, tenant.id, None)
    legacy = base64.urlsafe_b64encode(json.dumps({
        "created_at": events[0].created_at.isoformat(), "id": str(events[0].id),
    }).encode()).decode()
    replay, cursor, _ = await list_outbox(db, tenant.id, legacy)
    assert [event.id for event in replay] == [events[0].id]
    assert (await list_outbox(db, tenant.id, cursor))[0] == []
    with pytest.raises(ValueError, match="another tenant"):
        await list_outbox(db, uuid.uuid4(), cursor)


@pytest.mark.asyncio
async def test_sync_order_migration_preserves_history_and_future_publication(postgres_session):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    db = postgres_session
    tenant = Tenant(name="Migration", slug=f"migration-{uuid.uuid4().hex}")
    db.add(tenant)
    await db.commit()
    await audit(db, tenant.id, "historic", "test", "1", {}, None)
    await db.commit()
    original, _, _ = await list_outbox(db, tenant.id, None)
    original_id = original[0].id
    await db.commit()
    path = Path(__file__).resolve().parents[1] / "alembic/versions/0104_sync_delivery_order.py"
    spec = importlib.util.spec_from_file_location("sync_order_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    def roundtrip(connection):
        with Operations.context(MigrationContext.configure(connection)):
            migration.downgrade()
            migration.upgrade()

    async with db.bind.begin() as connection:
        await connection.run_sync(roundtrip)
    db.expunge_all()
    await audit(db, original[0].tenant_id, "new", "test", "2", {}, None)
    await db.commit()
    events, _, _ = await list_outbox(db, original[0].tenant_id, None)
    assert [event.action for event in events] == ["historic", "new"]
    assert events[0].id == original_id
    assert [event.delivery_sequence for event in events] == [1, 2]
