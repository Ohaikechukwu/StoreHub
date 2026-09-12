"""PostgreSQL concurrency checks for the ledger posting paths.

SQLite tests cannot exercise row locks (FOR UPDATE is a no-op there), which is
the gate the 2026-09-09 audit requires before production sign-off. Run with:

    RUN_POSTGRES_TESTS=1 TEST_DATABASE_URL=postgresql+asyncpg://postgres:…@host/test_… \
        python -m pytest tests/test_accounting_postgres.py -q

The fixture fails closed unless the URL names a disposable test_… database and
isolates every test in its own schema.
"""

import asyncio
import uuid
from datetime import date
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - register every mapped table
from app.models.accounting import FiscalPeriod, Payable
from app.models.base import Base
from app.models.catalog import Product
from app.models.organization import Branch, Tenant
from app.models.purchasing import PurchaseOrder, PurchaseOrderLine, Supplier
from postgres_safety import postgres_test_url

pytestmark = pytest.mark.integration


@pytest_asyncio.fixture
async def postgres_sessions():
    if __import__("os").getenv("RUN_POSTGRES_TESTS") != "1":
        pytest.skip("set RUN_POSTGRES_TESTS=1 to run PostgreSQL integration tests")
    url = postgres_test_url()
    schema = f"test_acct_{uuid.uuid4().hex}"
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await admin.dispose()


async def _seed_workspace(db):
    from app.models.user import User
    from app.services.common import account as account_helper

    tenant = Tenant(name="PG Tenant", slug=f"pg-{uuid.uuid4().hex[:8]}")
    user = User(email=f"pg-{uuid.uuid4().hex[:8]}@example.test", password_hash="test",
                full_name="PG Operator")
    db.add_all([tenant, user])
    await db.flush()
    db.add(FiscalPeriod(tenant_id=tenant.id, name="2026",
                        starts_on=date(2026, 1, 1), ends_on=date(2026, 12, 31)))
    branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
    supplier = Supplier(tenant_id=tenant.id, code="SUP-PG", name="PG Supplier")
    product = Product(tenant_id=tenant.id, sku="SKU-PG", name="PG item",
                      selling_price=Decimal("5.00"), cost_price=Decimal("1.00"),
                      pos_enabled=True)
    db.add_all([branch, supplier, product])
    await account_helper(db, tenant.id, "1000", "Cash", "asset")
    await db.flush()
    return tenant, branch, supplier, product, user


@pytest.mark.asyncio
async def test_concurrent_po_receipts_cannot_over_receive(postgres_sessions):
    """Two simultaneous receipts of the same outstanding quantity serialize on
    the order row lock: exactly one may post (M1 remediation holds on PG)."""
    from app.services.purchasing import receive_purchase_order

    async with postgres_sessions() as db:
        tenant, branch, supplier, product, _user = await _seed_workspace(db)
        tenant_id = tenant.id
        order = PurchaseOrder(tenant_id=tenant.id, branch_id=branch.id,
                              supplier_id=supplier.id,
                              order_number=f"PO-{uuid.uuid4().hex[:8]}",
                              status="approved", subtotal=Decimal("10.00"))
        db.add(order)
        await db.flush()
        line = PurchaseOrderLine(purchase_order_id=order.id, product_id=product.id,
                                 ordered_quantity=Decimal("10.000"), unit_cost=Decimal("1.00"))
        db.add(line)
        await db.commit()
        order_id, line_id = order.id, line.id

    async def attempt(quantity):
        async with postgres_sessions() as session:
            try:
                await receive_purchase_order(session, tenant_id, order_id,
                                             {"lines": [{"line_id": str(line_id),
                                                         "quantity": str(quantity)}]},
                                             "pg-device")
                await session.commit()
                return None
            except ValueError as error:
                await session.rollback()
                return str(error)

    results = await asyncio.gather(attempt(6), attempt(6))
    failures = [message for message in results if message]
    assert len(failures) == 1, results
    assert "exceeds outstanding" in failures[0]

    async with postgres_sessions() as db:
        refreshed_line = await db.get(PurchaseOrderLine, line_id)
        assert refreshed_line.received_quantity == Decimal("6.000")
        payable = (await db.scalars(text(
            "SELECT amount FROM payables WHERE source_id = :oid"), {"oid": order_id})).one()
        assert Decimal(payable) == Decimal("6.00")


@pytest.mark.asyncio
async def test_concurrent_payable_settlements_cannot_overpay(postgres_sessions):
    """Two simultaneous settlements of the same document serialize on the
    document row lock: the second must see the reduced balance."""
    from app.services.accounting import create_payable, settle_payable

    async with postgres_sessions() as db:
        tenant, branch, supplier, _product, user = await _seed_workspace(db)
        tenant_id = tenant.id
        from app.services.accounting import create_account
        offset = await create_account(db, tenant.id, {
            "code": "6100", "name": "Settlement test expense", "account_type": "expense"})
        await db.commit()
        document = await create_payable(db, tenant.id, {
            "supplier_id": supplier.id, "reference": "INV-PG-1",
            "description": "Concurrent settlement", "amount": "100.00",
            "offset_account_id": offset.id, "entry_date": date(2026, 3, 3),
        }, user.id)
        await db.commit()
        payable_id = document.id

    # Resolve the system cash account once; both attempts use it.
    async with postgres_sessions() as db:
        cash_id = (await db.execute(text(
            "SELECT id FROM accounts WHERE code = '1000'"))).scalar_one()

    async def attempt_with_cash(amount, cash, reference):
        async with postgres_sessions() as session:
            try:
                await settle_payable(session, tenant_id, payable_id, {
                    "amount": str(amount), "settled_on": "2026-03-05",
                    "payment_account_id": cash, "reference": reference,
                }, user.id)
                await session.commit()
                return None
            except ValueError as error:
                await session.rollback()
                return str(error)

    results = await asyncio.gather(attempt_with_cash(70, cash_id, "PAY-A"),
                                   attempt_with_cash(70, cash_id, "PAY-B"))
    failures = [message for message in results if message]
    assert len(failures) == 1, results
    assert "exceeds the payable balance" in failures[0]

    async with postgres_sessions() as db:
        payable = await db.get(Payable, payable_id)
        assert Decimal(payable.paid_amount) == Decimal("70.00")
