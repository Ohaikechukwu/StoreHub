"""Operational alerts: cooldowns, low-stock content, credit reminders."""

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
from app.models.accounting import FiscalPeriod, Receivable
from app.models.base import Base
from app.models.catalog import Product
from app.models.licensing import TenantModuleLicense
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.store import AlertDelivery, Customer
from app.models.user import User
from app.services import alerts as alerts_module
from app.services.alerts import (alert_settings, run_credit_reminders, run_daily_sales_summary,
                                 run_low_stock_alert, update_alert_settings)
from app.services.inventory import adjust_stock


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Alerts Tenant", slug=f"al-{uuid.uuid4().hex[:8]}")
        user = User(email=f"owner-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                    full_name="Owner")
        db.add_all([tenant, user])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store"],
                              feature_flags={"communications": {"provider": "console"}}))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        low = Product(tenant_id=tenant.id, sku="LOW-1", name="Fast mover",
                      selling_price=Decimal("10.00"), cost_price=Decimal("5.00"),
                      reorder_level=10, pos_enabled=True)
        healthy = Product(tenant_id=tenant.id, sku="OK-1", name="Steady item",
                          selling_price=Decimal("10.00"), cost_price=Decimal("5.00"),
                          reorder_level=5, pos_enabled=True)
        debtor = Customer(tenant_id=tenant.id, customer_number="CUS-DEBT", name="Overdue Buyer")
        db.add_all([branch, low, healthy, debtor])
        await db.flush()
        db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                            starts_on=date(date.today().year, 1, 1),
                            ends_on=date(date.today().year, 12, 31), status="open"))
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(low.id),
            "quantity": "3", "movement_type": "receive", "batch_number": "B-LOW",
            "unit_cost": "5.00",
        }, "test-device")
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(healthy.id),
            "quantity": "50", "movement_type": "receive", "batch_number": "B-OK",
            "unit_cost": "5.00",
        }, "test-device")
        # A 30-day-old unpaid credit sale of 120.
        db.add(Receivable(tenant_id=tenant.id, customer_id=debtor.id,
                          reference="CP01-TEST-DEBT", description="POS credit sale",
                          amount=Decimal("120.00"), received_amount=0, status="open",
                          branch_id=branch.id, due_date=date.today() - timedelta(days=30),
                          source_type="pos_credit_sale",
                          created_at=datetime.now(timezone.utc) - timedelta(days=30)))
        await db.commit()
        yield db, tenant, user, branch, low, healthy, debtor
        db.rollback()
    await engine.dispose()


@pytest.fixture
def delivery_log(monkeypatch):
    sent: list[dict] = []

    async def fake_deliver(**kwargs):
        sent.append(kwargs)
        from app.services.communication_delivery import DeliveryResult
        return DeliveryResult(provider_message_id="test-1")

    monkeypatch.setattr(alerts_module, "deliver", fake_deliver)
    return sent


@pytest.mark.asyncio
async def test_settings_roundtrip_normalises_recipients(workspace):
    db, tenant, *_ = workspace
    saved = await update_alert_settings(db, tenant.id, {
        "low_stock": {"enabled": True, "recipients": ["ops@example.com", " ", "08030000001"],
                      "cooldown_hours": "6"},
        "credit_reminder": {"enabled": True, "min_age_days": "7",
                            "recipients": ["credit@example.com"]},
        "bogus_key": {"should": "disappear"},
    })
    assert saved["low_stock"]["enabled"] is True
    assert saved["low_stock"]["cooldown_hours"] == 6
    assert saved["low_stock"]["recipients"] == ["ops@example.com", "08030000001"]
    assert saved["credit_reminder"]["min_age_days"] == 7
    assert "bogus_key" not in saved
    assert saved["daily_summary"]["enabled"] is False  # untouched keys keep defaults
    reread = alert_settings(await db.scalar(select(TenantSettings).where(
        TenantSettings.tenant_id == tenant.id)))
    assert reread == saved


@pytest.mark.asyncio
async def test_low_stock_alert_reports_only_low_products_with_cooldown(workspace, delivery_log):
    db, tenant, user, branch, low, healthy, debtor = workspace
    await update_alert_settings(db, tenant.id, {
        "low_stock": {"enabled": True, "recipients": ["ops@example.com"]},
    })
    sent = await run_low_stock_alert(db, tenant.id)
    await db.commit()
    assert sent == 1
    message = delivery_log[0]["message"]
    assert "Fast mover" in message and "LOW-1" in message
    assert "Steady item" not in message
    assert delivery_log[0]["channel"] == "email"

    # Cooldown: an immediate second run sends nothing.
    again = await run_low_stock_alert(db, tenant.id)
    assert again == 0
    assert len(delivery_log) == 1
    cooldown = await db.scalar(select(AlertDelivery).where(
        AlertDelivery.tenant_id == tenant.id, AlertDelivery.alert_type == "low_stock"))
    assert cooldown.dedupe_key == str(branch.id)


@pytest.mark.asyncio
async def test_credit_reminder_honours_age_and_per_debtor_cooldown(workspace, delivery_log):
    db, tenant, user, branch, low, healthy, debtor = workspace
    await update_alert_settings(db, tenant.id, {
        "credit_reminder": {"enabled": True, "min_age_days": "7",
                            "recipients": ["credit@example.com"]},
    })
    sent = await run_credit_reminders(db, tenant.id)
    await db.commit()
    assert sent == 1
    assert "Overdue Buyer" in delivery_log[0]["message"]
    assert "120" in delivery_log[0]["message"]

    # Second pass within the weekly cooldown: silent.
    assert await run_credit_reminders(db, tenant.id) == 0


@pytest.mark.asyncio
async def test_daily_summary_disabled_sends_nothing_and_enabled_sends_once(workspace, delivery_log):
    db, tenant, user, branch, low, healthy, debtor = workspace
    # Disabled: nothing.
    assert await run_daily_sales_summary(db, tenant.id) == 0
    await update_alert_settings(db, tenant.id, {
        "daily_summary": {"enabled": True, "recipients": ["owner@example.com"]},
    })
    sent = await run_daily_sales_summary(db, tenant.id)
    assert sent == 1
    message = delivery_log[-1]["message"]
    assert "Sales summary" in message

    # Same-day rerun is suppressed by the cooldown.
    assert await run_daily_sales_summary(db, tenant.id) == 0


@pytest.mark.asyncio
async def test_alert_settings_api_permissions(workspace):
    db, tenant, user, branch, low, healthy, debtor = workspace
    roles = await create_default_roles(db, tenant.id)
    app = FastAPI()
    from app.api.store import router as store_router
    app.include_router(store_router)
    from app.core.security import load_active_actor
    from app.models.user import TenantMembership
    membership = TenantMembership(tenant_id=tenant.id, user_id=user.id,
                                  role="cashier", role_id=roles["cashier"].id, active=True)
    db.add(membership)
    await db.commit()
    actor = await load_active_actor(db, user.id, tenant.id)
    app.dependency_overrides[current_actor] = lambda: actor
    app.dependency_overrides[get_db] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        denied = await client.put("/store/alert-settings", json={
            "low_stock": {"enabled": True, "recipients": ["x@example.com"]}})
        assert denied.status_code == 403  # cashier cannot reconfigure alerts
    membership.role, membership.role_id = "owner", roles["owner"].id
    await db.commit()
    actor = await load_active_actor(db, user.id, tenant.id)
    app.dependency_overrides[current_actor] = lambda: actor
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        saved = await client.put("/store/alert-settings", json={
            "low_stock": {"enabled": True, "recipients": ["ops@example.com"]}})
        assert saved.status_code == 200
        assert saved.json()["low_stock"]["enabled"] is True
        read = await client.get("/store/alert-settings")
        assert read.status_code == 200
        assert read.json()["low_stock"]["recipients"] == ["ops@example.com"]
