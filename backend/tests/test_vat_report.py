"""VAT return: output from sales, input from expenses, net payable."""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401
from app.models.accounting import FiscalPeriod
from app.models.base import Base
from app.models.catalog import Product
from app.models.licensing import TenantModuleLicense
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.sales import CashPoint, CashSession, Sale
from app.models.store import Expense, TaxRate
from app.models.user import User
from app.services.inventory import adjust_stock
from app.services.pos import create_sale
from app.services.reports import vat_report


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="VAT Tenant", slug=f"vat-{uuid.uuid4().hex[:8]}")
        user = User(email=f"cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                    full_name="Cashier")
        db.add_all([tenant, user])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store", "accounting"]))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="accounting", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product = Product(tenant_id=tenant.id, sku="SKU-V", name="Taxed item",
                          selling_price=Decimal("100.00"), cost_price=Decimal("50.00"),
                          pos_enabled=True)
        db.add_all([branch, product, TaxRate(tenant_id=tenant.id, name="VAT 7.5%",
                                             rate=Decimal("7.5"), active=True)])
        await db.flush()
        db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                            starts_on=date(date.today().year, 1, 1),
                            ends_on=date(date.today().year, 12, 31), status="open"))
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "100", "movement_type": "receive", "batch_number": "B-1",
            "unit_cost": "50.00",
        }, "test-device")
        cash_point = CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=1)
        db.add(cash_point)
        await db.flush()
        session = CashSession(tenant_id=tenant.id, branch_id=branch.id,
                              cash_point_id=cash_point.id, operator_id=user.id,
                              session_number=f"CS-{uuid.uuid4().hex[:12]}", opening_cash=0)
        db.add(session)
        await db.commit()
        yield db, tenant, user, branch, product, session
        db.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_vat_return_sums_output_input_and_net(workspace):
    db, tenant, user, branch, product, session = workspace
    # Two taxed sales: 100 each at 7.5% → 7.50 VAT each.
    for _ in range(2):
        await create_sale(db, tenant.id, {
            "branch_id": str(branch.id), "cash_session_id": str(session.id),
            "sold_by_user_id": str(user.id), "tax_rate": Decimal("7.5"),
            "lines": [{"product_id": str(product.id), "quantity": "1", "unit_price": "100.00"}],
            "payments": [{"method": "cash", "amount": "107.50"}],
        }, "test-device")
    db.add(Expense(tenant_id=tenant.id, category="utilities", description="Generator diesel",
                   amount=Decimal("40.00"), tax_amount=Decimal("3.00"),
                   payment_method="cash", status="posted"))
    await db.commit()

    report = await vat_report(db, tenant.id, date.today(), date.today())
    assert Decimal(report["output_vat"]) == Decimal("15.00")
    assert report["output_sales_count"] == 2
    assert Decimal(report["input_vat"]) == Decimal("3.00")
    assert Decimal(report["net_vat_payable"]) == Decimal("12.00")


@pytest.mark.asyncio
async def test_voided_sales_leave_the_vat_return(workspace):
    db, tenant, user, branch, product, session = workspace
    sale = await create_sale(db, tenant.id, {
        "branch_id": str(branch.id), "cash_session_id": str(session.id),
        "sold_by_user_id": str(user.id), "tax_rate": Decimal("7.5"),
        "lines": [{"product_id": str(product.id), "quantity": "1", "unit_price": "100.00"}],
        "payments": [{"method": "cash", "amount": "107.50"}],
    }, "test-device")
    await db.commit()
    posted = (await db.scalars(select(Sale))).one()
    posted.status = "voided"
    await db.commit()
    report = await vat_report(db, tenant.id, date.today(), date.today())
    assert Decimal(report["output_vat"]) == Decimal("0.00")
    assert Decimal(report["net_vat_payable"]) == Decimal("0.00")
