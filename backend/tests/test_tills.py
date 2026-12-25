"""Till PCs: pairing, terminal binding, and per-PC session enforcement."""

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
from app.models.accounting import FiscalPeriod
from app.models.base import Base
from app.models.catalog import Product
from app.models.licensing import TenantModuleLicense
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.sales import CashPoint, TillDevice
from app.models.user import User
from app.services.inventory import adjust_stock
from app.services.pos import create_sale, open_cash_session


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Till Tenant", slug=f"td-{uuid.uuid4().hex[:8]}")
        admin = User(email=f"admin-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                     full_name="Admin")
        cashier = User(email=f"cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                       full_name="Cashier")
        db.add_all([tenant, admin, cashier])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store"]))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product = Product(tenant_id=tenant.id, sku="SKU-T", name="Till item",
                          selling_price=Decimal("25.00"), cost_price=Decimal("10.00"),
                          pos_enabled=True)
        db.add_all([branch, product])
        await db.flush()
        db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                            starts_on=date(date.today().year, 1, 1),
                            ends_on=date(date.today().year, 12, 31), status="open"))
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "100", "movement_type": "receive", "batch_number": "B-1",
            "unit_cost": "10.00",
        }, "test-device")
        point = CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=1)
        db.add(point)
        await db.flush()
        roles = await create_default_roles(db, tenant.id)
        from app.models.user import TenantMembership
        db.add(TenantMembership(tenant_id=tenant.id, user_id=admin.id,
                                role="owner", role_id=roles["owner"].id, active=True))
        db.add(TenantMembership(tenant_id=tenant.id, user_id=cashier.id,
                                role="cashier", role_id=roles["cashier"].id, active=True))
        await db.commit()
        yield db, tenant, admin, cashier, branch, product, point
        db.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_register_approve_bind_and_session_enforcement(workspace):
    db, tenant, admin, cashier, branch, product, point = workspace
    till_code = "TILL-A1"
    await open_cash_session(db, tenant.id, branch.id, point.id, admin.id,
                            Decimal("0"), "test-device")
    await db.commit()

    # A bound terminal refuses a session without the paired PC's code...
    db.add(TillDevice(tenant_id=tenant.id, branch_id=branch.id, device_code=till_code,
                      name="Till by the window", status="approved",
                      cash_point_id=point.id, approved_by_user_id=admin.id))
    await db.commit()
    from app.models.sales import CashSession
    with pytest.raises(ValueError, match="bound to till 'Till by the window'"):
        await open_cash_session(db, tenant.id, branch.id, point.id, admin.id,
                                Decimal("0"), "test-device")
    # ...and with the wrong code.
    with pytest.raises(ValueError, match="bound to till"):
        await open_cash_session(db, tenant.id, branch.id, point.id, admin.id,
                                Decimal("0"), "test-device", till_device_code="WRONG-PC")
    # The failed attempts opened nothing; the pre-binding session still runs.
    open_session = (await db.scalars(select(CashSession).where(
        CashSession.status == "open"))).one()
    # The paired PC itself opens fine: close the old session, reopen with the code.
    open_session.status = "closed"
    open_session.closed_at = datetime.now(timezone.utc)
    await db.commit()
    await open_cash_session(db, tenant.id, branch.id, point.id, admin.id,
                            Decimal("0"), "test-device", till_device_code=till_code)
    await db.commit()
    paired_session = (await db.scalars(select(CashSession).where(
        CashSession.status == "open"))).one()
    sale = await create_sale(db, tenant.id, {
        "branch_id": str(branch.id), "cash_session_id": str(paired_session.id),
        "sold_by_user_id": str(admin.id),
        "lines": [{"product_id": str(product.id), "quantity": "1", "unit_price": "25.00"}],
        "payments": [{"method": "cash", "amount": "25.00"}],
    }, "test-device")
    await db.commit()
    assert sale["receipt_number"]


@pytest.mark.asyncio
async def test_till_api_register_approve_revoke_and_unbound_sessions(workspace):
    db, tenant, admin, cashier, branch, product, point = workspace
    app = FastAPI()
    from app.api.tills import router as tills_router
    app.include_router(tills_router)
    from app.core.security import load_active_actor

    # Cashier self-registers the till PC after signing in on that machine.
    cashier_actor = await load_active_actor(db, cashier.id, tenant.id)
    app.dependency_overrides[current_actor] = lambda: cashier_actor
    app.dependency_overrides[get_db] = lambda: db
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        registered = await client.post("/tills/register", json={
            "device_code": "TILL-B2", "name": "Till at the door", "branch_id": str(branch.id),
        })
        assert registered.status_code == 200
        assert registered.json()["status"] == "pending"
        # Cashier cannot approve or list (needs terminal management).
        assert (await client.post(f"/tills/{registered.json()['id']}/approve")).status_code == 403
        assert (await client.get("/tills")).status_code == 403

    admin_actor = await load_active_actor(db, admin.id, tenant.id)
    app.dependency_overrides[current_actor] = lambda: admin_actor
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        till_id = registered.json()["id"]
        # An unapproved till cannot be bound.
        bound_early = await client.post(f"/tills/{till_id}/bind", json={"cash_point_id": str(point.id)})
        assert bound_early.status_code == 400
        approved = await client.post(f"/tills/{till_id}/approve")
        assert approved.status_code == 200
        bound = await client.post(f"/tills/{till_id}/bind", json={"cash_point_id": str(point.id)})
        assert bound.status_code == 200
        assert bound.json()["cash_point_number"] == 1
        listed = await client.get("/tills")
        assert any(item["device_code"] == "TILL-B2" and item["cash_point_number"] == 1
                   for item in listed.json())
        # Releasing the terminal unbinds; sessions open freely again.
        unbound = await client.post(f"/tills/{till_id}/bind", json={"cash_point_id": None})
        assert unbound.status_code == 200
        await open_cash_session(db, tenant.id, branch.id, point.id, admin.id,
                                Decimal("0"), "test-device")
        # Revoking after unbind clears the binding and blocks future binds.
        revoked = await client.post(f"/tills/{till_id}/revoke")
        assert revoked.status_code == 200
        assert revoked.json()["status"] == "revoked"
