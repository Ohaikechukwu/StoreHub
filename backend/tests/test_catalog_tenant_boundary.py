"""The legacy bootstrap tenant endpoint is local-development only."""

import uuid
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - register mapped tables
from app.api.catalog import create_tenant
from app.core.config import settings
from app.models.audit import AuditEvent
from app.models.base import Base
from app.models.catalog import Product
from app.models.organization import Tenant
from app.schemas.catalog import TenantCreate


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_legacy_tenant_bootstrap_is_hidden_outside_local_development(monkeypatch):
    engine, sessions = await make_session()
    async with sessions() as db:
        monkeypatch.setattr(settings, "environment", "production")
        with pytest.raises(HTTPException) as denied:
            await create_tenant(TenantCreate(name="Untrusted", slug=f"untrusted-{uuid.uuid4().hex[:8]}"), db)
        assert denied.value.status_code == 404
        assert await db.scalar(select(Tenant.id)) is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_legacy_tenant_bootstrap_remains_available_for_local_setup(monkeypatch):
    engine, sessions = await make_session()
    async with sessions() as db:
        monkeypatch.setattr(settings, "environment", "development")
        created = await create_tenant(TenantCreate(name="Local", slug=f"local-{uuid.uuid4().hex[:8]}"), db)
        assert created["name"] == "Local"
    await engine.dispose()


@pytest.mark.asyncio
async def test_product_update_toggles_pos_sellability_and_audits_it():
    """The product-editor 'Sell at POS' checkbox round-trips, and every grant
    or revoke lands in the audit before/after diff — a manual override must be
    as traceable as the PO-receipt grant it bypasses."""
    import httpx

    from app.core.security import CurrentActor, current_actor
    from app.db.session import get_db
    from app.main import app

    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="POS Toggle Tenant", slug=f"pos-toggle-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        product = Product(tenant_id=tenant.id, sku="TOGGLE-1", name="Toggle item",
                          selling_price=Decimal("100.00"), cost_price=Decimal("50.00"))
        db.add_all([tenant, product])
        await db.commit()

        actor = CurrentActor(user_id=uuid.uuid4(), tenant_id=tenant.id, role="owner",
                             branch_ids=set(), attributes={}, membership_attributes={})

        async def override_db():
            yield db

        async def override_actor():
            return actor

        import app.api.catalog as catalog_api

        async def fake_authorize(*args, **kwargs):
            return None

        saved_authorize = catalog_api.authorize
        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[current_actor] = override_actor
        try:
            catalog_api.authorize = fake_authorize
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                grant = await client.put(f"/api/v1/catalog/products/{product.id}", json={
                    "tenant_id": str(tenant.id), "pos_enabled": True})
                assert grant.status_code == 200, grant.text
                assert grant.json()["pos_enabled"] is True
                revoke = await client.put(f"/api/v1/catalog/products/{product.id}", json={
                    "tenant_id": str(tenant.id), "pos_enabled": False})
                assert revoke.status_code == 200, revoke.text
                assert revoke.json()["pos_enabled"] is False
        finally:
            catalog_api.authorize = saved_authorize
            app.dependency_overrides.pop(get_db, None)
            app.dependency_overrides.pop(current_actor, None)

        await db.refresh(product)
        assert product.pos_enabled is False
        events = (await db.scalars(select(AuditEvent).where(
            AuditEvent.tenant_id == tenant.id, AuditEvent.action == "product.updated",
            AuditEvent.entity_id == str(product.id),
        ).order_by(AuditEvent.created_at))).all()
        assert [event.after_data["pos_enabled"] for event in events] == [True, False]
        assert [event.before_data["pos_enabled"] for event in events] == [False, True]
    await engine.dispose()
