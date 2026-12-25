"""Sync hardening: dead-lettering, repair requeue, tenant stores overview."""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401
from app.core.authorization import create_default_roles
from app.core.security import current_actor
from app.db.session import get_db
from app.models.base import Base
from app.models.catalog import Product
from app.models.edge import LocalReplicationOutbox, StoreNode
from app.models.licensing import TenantModuleLicense
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.sales import Sale
from app.models.user import User
from app.schemas.edge import EdgeHealthReport
from app.workers.edge_sync_agent import mark_exchange_result


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Sync Tenant", slug=f"sy-{uuid.uuid4().hex[:8]}")
        owner = User(email=f"owner-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                     full_name="Owner")
        db.add_all([tenant, owner])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store"]))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product = Product(tenant_id=tenant.id, sku="SKU-S", name="Sync item",
                          selling_price=Decimal("50.00"), cost_price=Decimal("20.00"),
                          pos_enabled=True)
        db.add_all([branch, product])
        await db.flush()
        roles = await create_default_roles(db, tenant.id)
        from app.models.user import TenantMembership
        db.add(TenantMembership(tenant_id=tenant.id, user_id=owner.id,
                                role="owner", role_id=roles["owner"].id, active=True))
        await db.commit()
        yield db, tenant, owner, branch, product
        db.rollback()
    await engine.dispose()


def test_health_report_carries_the_failed_count():
    report = EdgeHealthReport(app_version="0.1.0", database_ready=True,
                              bootstrap_complete=True, disk_free_bytes=10 ** 9,
                              pending_outbox_count=3, failed_outbox_count=1,
                              oldest_pending_seconds=90)
    assert report.failed_outbox_count == 1


@pytest.mark.asyncio
async def test_poison_command_dead_letters_after_max_attempts(workspace, monkeypatch):
    db, tenant, owner, branch, product = workspace
    # The agent opens its own sessions through the module-global SessionLocal;
    # point it at this test's engine so the recorder edits our row.
    import app.workers.edge_sync_agent as agent_module
    maker = async_sessionmaker(db.bind, expire_on_commit=False)
    monkeypatch.setattr(agent_module, "SessionLocal", maker)
    message_id = uuid.uuid4().hex
    db.add(LocalReplicationOutbox(tenant_id=tenant.id, origin_sequence=1,
                                  message_id=message_id, command_type="sale.create",
                                  actor_user_id=owner.id, payload={"x": 1},
                                  status="retrying", attempts=11,
                                  last_error="earlier failure"))
    await db.commit()
    # The twelfth rejection dead-letters instead of retrying forever, so the
    # queue head is never blocked by a poison command.
    await mark_exchange_result(message_id, {"status": "rejected", "error": "validation failed"})
    record = (await db.scalars(select(LocalReplicationOutbox).where(
        LocalReplicationOutbox.message_id == message_id))).one()
    assert record.status == "failed"
    assert record.attempts == 12


@pytest.mark.asyncio
async def test_failed_command_requeue_returns_it_to_the_queue(workspace):
    db, tenant, owner, branch, product = workspace
    message_id = uuid.uuid4().hex
    db.add(LocalReplicationOutbox(tenant_id=tenant.id, origin_sequence=2,
                                  message_id=message_id, command_type="sale.create",
                                  actor_user_id=owner.id, payload={"x": 1},
                                  status="failed", attempts=12,
                                  last_error="validation failed"))
    await db.commit()
    app = FastAPI()
    from app.api.sync import router as sync_router
    app.include_router(sync_router)
    from app.core.security import load_active_actor
    actor = await load_active_actor(db, owner.id, tenant.id)
    app.dependency_overrides[current_actor] = lambda: actor
    app.dependency_overrides[get_db] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        listed = await client.get("/sync/local/failed")
        assert listed.status_code == 200
        assert listed.json()[0]["message_id"] == message_id
        assert "validation failed" in listed.json()[0]["last_error"]
        requeued = await client.post(f"/sync/local/failed/{message_id}/requeue")
        assert requeued.status_code == 200
        assert requeued.json()["status"] == "pending"
        again = await client.post(f"/sync/local/failed/{message_id}/requeue")
        assert again.status_code == 409


@pytest.mark.asyncio
async def test_tenant_overview_reports_branch_sales_and_node_health(workspace):
    db, tenant, owner, branch, product = workspace
    now = datetime.now(timezone.utc)
    db.add(Sale(tenant_id=tenant.id, branch_id=branch.id, receipt_number="CP01-T-1",
                status="posted", subtotal=Decimal("50.00"), discount=Decimal("0"),
                promotion_discount=Decimal("0"), tax_rate=Decimal("0"),
                tax_amount=Decimal("0"), total=Decimal("50.00"),
                created_at=now))
    node = StoreNode(tenant_id=tenant.id, node_key=f"node-{uuid.uuid4().hex[:8]}",
                     name="Main hub", branch_ids=[str(branch.id)],
                     secret_hash="x" * 64, active=True,
                     last_seen_at=datetime.now(timezone.utc) - timedelta(minutes=2),
                     health={"pending_outbox_count": 2, "failed_outbox_count": 0,
                             "database_ready": True, "bootstrap_complete": True})
    db.add(node)
    await db.commit()

    app = FastAPI()
    from app.api.edge import router as edge_router
    app.include_router(edge_router)
    from app.core.security import load_active_actor
    actor = await load_active_actor(db, owner.id, tenant.id)
    app.dependency_overrides[current_actor] = lambda: actor
    app.dependency_overrides[get_db] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/edge/tenant/overview")
        assert response.status_code == 200
        payload = response.json()
    assert payload["branches"][0]["name"] == "Main"
    assert Decimal(payload["branches"][0]["net_sales"]) == Decimal("50.00")
    assert payload["branches"][0]["sale_count"] == 1
    assert payload["nodes"][0]["sync_status"] == "syncing"  # 2 pending commands
    assert payload["nodes"][0]["pending_commands"] == 2
