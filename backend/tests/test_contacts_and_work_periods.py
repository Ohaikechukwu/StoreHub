import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - register the complete test schema
from app.models.audit import AuditEvent
from app.models.base import Base
from app.models.organization import Branch, Tenant
from app.models.purchasing import PurchaseOrder, Supplier
from app.models.sales import CashPoint, CashSession, Sale
from app.models.store import Customer
from app.models.user import User
from app.services.pos import close_due_cash_sessions, open_cash_session
from app.services.purchasing import generate_supplier_code, remove_supplier
from app.services.store import remove_customer


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def contact_fixture(db):
    tenant = Tenant(name="Test tenant", slug=f"test-{uuid.uuid4().hex[:8]}")
    user = User(email=f"staff-{uuid.uuid4().hex[:8]}@example.test", password_hash="test",
                full_name="Store staff")
    db.add_all([tenant, user])
    await db.flush()
    branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
    removable_customer = Customer(tenant_id=tenant.id, customer_number="CUS-REMOVE", name="Remove me")
    retained_customer = Customer(tenant_id=tenant.id, customer_number="CUS-HISTORY", name="Keep me")
    removable_supplier = Supplier(tenant_id=tenant.id, name="Remove supplier", code="SUP-REMOVE")
    retained_supplier = Supplier(tenant_id=tenant.id, name="Keep supplier", code="SUP-HISTORY")
    db.add_all([branch, removable_customer, retained_customer, removable_supplier, retained_supplier])
    await db.flush()
    db.add_all([
        Sale(tenant_id=tenant.id, branch_id=branch.id, customer_id=retained_customer.id,
             receipt_number=f"RCP-{uuid.uuid4().hex[:12]}", subtotal=0, discount=0, total=0),
        PurchaseOrder(tenant_id=tenant.id, branch_id=branch.id, supplier_id=retained_supplier.id,
                      order_number=f"PO-{uuid.uuid4().hex[:12]}", subtotal=0),
    ])
    await db.flush()
    return tenant, user, branch, removable_customer, retained_customer, removable_supplier, retained_supplier


@pytest.mark.asyncio
async def test_contacts_can_be_removed_only_when_they_have_no_transaction_history():
    engine, sessions = await make_session()
    async with sessions() as db:
        (tenant, _user, _branch, removable_customer, retained_customer,
         removable_supplier, retained_supplier) = await contact_fixture(db)

        assert await remove_customer(db, tenant.id, removable_customer.id, "test-device") == {
            "id": str(removable_customer.id), "status": "removed",
        }
        assert await remove_supplier(db, tenant.id, removable_supplier.id, "test-device") == {
            "id": str(removable_supplier.id), "status": "removed",
        }
        with pytest.raises(ValueError, match="customer has transaction history"):
            await remove_customer(db, tenant.id, retained_customer.id, "test-device")
        with pytest.raises(ValueError, match="supplier has purchase or payable history"):
            await remove_supplier(db, tenant.id, retained_supplier.id, "test-device")
        assert await db.get(Customer, removable_customer.id) is None
        assert await db.get(Supplier, removable_supplier.id) is None
        actions = set((await db.scalars(select(AuditEvent.action).where(
            AuditEvent.tenant_id == tenant.id))).all())
        assert {"customer.removed", "supplier.removed"}.issubset(actions)
        await db.commit()


@pytest.mark.asyncio
async def test_supplier_codes_are_generated_per_tenant():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="Generated supplier tenant", slug=f"generated-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        first = await generate_supplier_code(db, tenant.id)
        db.add(Supplier(tenant_id=tenant.id, name="First supplier", code=first))
        await db.flush()
        second = await generate_supplier_code(db, tenant.id)
        assert first.startswith("SUP-")
        assert second.startswith("SUP-")
        assert first != second
    await engine.dispose()

@pytest.mark.asyncio
async def test_due_work_period_auto_closes_terminal_without_fabricating_cash_count():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="Test tenant", slug=f"test-{uuid.uuid4().hex[:8]}")
        user = User(email=f"cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="test",
                    full_name="Cashier")
        db.add_all([tenant, user])
        await db.flush()
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        db.add(branch)
        await db.flush()
        point = CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=1)
        db.add(point)
        await db.flush()

        now = datetime.now(timezone.utc)
        opened = await open_cash_session(
            db, tenant.id, branch.id, point.id, user.id, Decimal("125.00"), "test-device",
            work_period_started_at=now - timedelta(hours=8),
            work_period_ends_at=now + timedelta(minutes=1),
        )
        assert await close_due_cash_sessions(db, now=now + timedelta(minutes=2), tenant_id=tenant.id) == 1
        await db.commit()

        closed = await db.get(CashSession, uuid.UUID(opened["cash_session_id"]))
        assert closed.status == "auto_closed"
        assert closed.closure_reason == "work_period_elapsed"
        assert closed.closing_cash is None
        assert closed.expected_cash == Decimal("125.00")
        assert "physical cash was not counted" in closed.closing_notes
        audit_event = await db.scalar(select(AuditEvent).where(
            AuditEvent.action == "cash_session.auto_closed", AuditEvent.entity_id == str(closed.id)))
        assert audit_event is not None

        # An expired work period frees the terminal for its next operator/session.
        reopened = await open_cash_session(
            db, tenant.id, branch.id, point.id, user.id, Decimal("0"), "test-device",
            work_period_started_at=datetime.now(timezone.utc) - timedelta(seconds=1),
            work_period_ends_at=datetime.now(timezone.utc) + timedelta(hours=8),
        )
        assert reopened["status"] == "open"
    await engine.dispose()
