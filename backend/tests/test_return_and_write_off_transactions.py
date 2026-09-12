import uuid
from datetime import datetime
from decimal import Decimal

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables for the test schema
from app.api.platform import assign_tenant_subscription_plan
from app.api.pos import assert_receipt_void_admin, return_receipt
from app.core.security import CurrentActor
from app.models.rbac import Role
from app.models.user import TenantMembership
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.audit import AuditEvent
from app.models.base import Base
from app.models.catalog import Product
from app.models.inventory import InventoryWriteOff, ProductBatch, StockBalance
from app.models.licensing import LicensePlan
from app.models.organization import Branch, Tenant
from app.models.sales import CashPoint, CashSession, Sale, SaleReturn, SaleReturnLine
from app.models.store import TaxRate
from app.models.user import User
from app.schemas.platform import PlatformTenantSubscriptionUpdate
from app.services.inventory import adjust_stock, write_off_stock
from app.services.pos import (
    create_sale,
    close_cash_session,
    open_cash_session,
    refund_sale,
    void_sale,
    void_sale_return,
)
from app.services.reports import sales_report
from app.services.store import sales_summary


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def sale_fixture(db):
    tenant = Tenant(name="Test Tenant", slug=f"test-{uuid.uuid4().hex[:8]}")
    user = User(email=f"staff-{uuid.uuid4().hex[:8]}@example.test", password_hash="test",
                full_name="Refund staff")
    db.add_all([tenant, user])
    await db.flush()
    # Capability checks (e.g. pos.receipts.void) evaluate against the RBAC
    # tables and module licensing, so a realistic fixture seeds roles, the
    # settings row enabling modules, and the module licenses themselves.
    from app.core.authorization import create_default_roles
    from app.models.licensing import TenantModuleLicense
    from app.models.organization import TenantSettings
    await create_default_roles(db, tenant.id)
    db.add(TenantSettings(tenant_id=tenant.id,
                          enabled_modules=["store", "inventory", "stock", "accounting"]))
    for module in ("store", "inventory", "stock", "accounting"):
        db.add(TenantModuleLicense(tenant_id=tenant.id, module=module, active=True,
                                   expires_at=datetime(2099, 1, 1)))
    await db.flush()
    branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
    product = Product(tenant_id=tenant.id, sku="SKU-1", name="Test item",
                      selling_price=Decimal("10.00"), cost_price=Decimal("5.00"), pos_enabled=True)
    db.add_all([branch, product])
    await db.flush()
    cash_point = CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=1)
    db.add(cash_point)
    await db.flush()
    await adjust_stock(db, tenant.id, {
        "branch_id": str(branch.id), "product_id": str(product.id),
        "quantity": "10", "movement_type": "receive", "batch_number": "B-1",
        "expiry_date": "2030-01-01", "unit_cost": "5.00",
    }, "test-device")
    cash_session = CashSession(tenant_id=tenant.id, branch_id=branch.id, cash_point_id=cash_point.id,
                               operator_id=user.id,
                               session_number=f"CS-{uuid.uuid4().hex[:12]}", opening_cash=0)
    db.add(cash_session)
    await db.flush()
    sale_result = await create_sale(db, tenant.id, {
        "branch_id": str(branch.id), "cash_session_id": str(cash_session.id),
        "sold_by_user_id": str(user.id),
        "lines": [{"product_id": str(product.id), "quantity": "3", "unit_price": "10.00"}],
        "payments": [{"method": "cash", "amount": "30.00"}], "discount": "0",
    }, "test-device")
    sale = await db.get(Sale, uuid.UUID(sale_result["sale_id"]))
    return tenant, user, branch, product, cash_session, sale


@pytest.mark.asyncio
async def test_return_rejects_repeated_lines_and_voids_receipts_without_losing_audit_history():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(db)
        initial_report = await sales_report(db, tenant.id)
        assert initial_report["margin_status"] == "complete"
        assert Decimal(initial_report["cost_of_goods_sold"]) == Decimal("15.00")
        assert Decimal(initial_report["gross_profit"]) == Decimal("15.00")
        duplicate_line_payload = {
            "reason": "Customer changed their mind",
            "lines": [
                {"product_id": str(product.id), "quantity": "2"},
                {"product_id": str(product.id), "quantity": "2"},
            ],
            "refund_method": "credit_note", "item_condition": "resellable",
            "cash_session_id": str(cash_session.id), "refunded_by_user_id": str(user.id),
        }
        with pytest.raises(ValueError, match="refund quantity exceeds sale quantity"):
            await refund_sale(db, tenant.id, sale.id, duplicate_line_payload, "test-device")

        with pytest.raises(ValueError, match="whole unit quantities"):
            await refund_sale(db, tenant.id, sale.id, {
                **duplicate_line_payload,
                "lines": [{"product_id": str(product.id), "quantity": "0.002"}],
            }, "test-device")

        result = await refund_sale(db, tenant.id, sale.id, {
            **duplicate_line_payload,
            "lines": [{"product_id": str(product.id), "quantity": "2"}],
        }, "test-device")
        await db.commit()

        returned = await db.get(SaleReturn, uuid.UUID(result["sale_return_id"]))
        sale = await db.get(Sale, sale.id)
        balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
            StockBalance.product_id == product.id))
        return_lines = (await db.scalars(select(SaleReturnLine).where(
            SaleReturnLine.sale_return_id == returned.id))).all()
        credit_notes = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "2200"))
        revenue = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "4000"))
        inventory_account = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "1200"))
        cogs = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "5000"))
        journal_lines = (await db.scalars(select(JournalLine).join(
            JournalEntry, JournalEntry.id == JournalLine.journal_entry_id).where(
            JournalEntry.reference_id == returned.id))).all()
        audit_event = await db.scalar(select(AuditEvent).where(
            AuditEvent.action == "sale.refunded", AuditEvent.entity_id == str(returned.id)))

        assert returned.cash_session_id is None
        assert sale.receipt_number.startswith("CP01-")
        assert returned.refund_method == "credit_note"
        assert returned.total == Decimal("20.00")
        assert sale.status == "partially_refunded"
        assert balance.quantity == Decimal("9.000")
        assert len(return_lines) == 1
        assert return_lines[0].quantity == Decimal("2.000")
        assert return_lines[0].unit_cost == Decimal("5.00")
        assert credit_notes is not None
        assert revenue is not None and inventory_account is not None and cogs is not None
        assert len(journal_lines) == 4
        credit_line = next(line for line in journal_lines if line.account_id == credit_notes.id)
        revenue_line = next(line for line in journal_lines if line.account_id == revenue.id)
        inventory_line = next(line for line in journal_lines if line.account_id == inventory_account.id)
        cogs_line = next(line for line in journal_lines if line.account_id == cogs.id)
        assert (credit_line.debit, credit_line.credit) == (Decimal("0.00"), Decimal("20.00"))
        assert (revenue_line.debit, revenue_line.credit) == (Decimal("20.00"), Decimal("0.00"))
        assert (inventory_line.debit, inventory_line.credit) == (Decimal("10.00"), Decimal("0.00"))
        assert (cogs_line.debit, cogs_line.credit) == (Decimal("0.00"), Decimal("10.00"))
        assert audit_event is not None
        assert audit_event.after_data["journal_entry_id"]
        receipt = await return_receipt(db, returned)
        assert receipt["return_number"].startswith("RET-")
        assert receipt["original_receipt_number"] == sale.receipt_number
        assert receipt["lines"] == [{
            "product_id": str(product.id), "name": product.name, "stock_code": product.sku,
            "unit": product.unit, "quantity": "2.000", "unit_price": "10.00",
            "line_total": "20.00",
        }]

        return_void = await void_sale_return(
            db, tenant.id, returned.id, "Return entered in error", "test-device")
        await db.commit()
        balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
            StockBalance.product_id == product.id))
        return_void_audit = await db.scalar(select(AuditEvent).where(
            AuditEvent.action == "sale_return.voided", AuditEvent.entity_id == str(returned.id)))
        assert return_void["status"] == "voided"
        assert returned.status == "voided"
        assert sale.status == "posted"
        assert balance.quantity == Decimal("7.000")
        assert return_void_audit is not None

        sale_void = await void_sale(db, tenant.id, sale.id, "Sale entered in error", "test-device")
        await db.commit()
        balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
            StockBalance.product_id == product.id))
        sale_void_audit = await db.scalar(select(AuditEvent).where(
            AuditEvent.action == "sale.voided", AuditEvent.entity_id == str(sale.id)))
        assert sale_void["status"] == "voided"
        assert sale.status == "voided"
        assert balance.quantity == Decimal("10.000")
        assert sale_void_audit is not None
        report = await sales_report(db, tenant.id)
        summary = await sales_summary(db, tenant.id)
        assert Decimal(report["gross_sales"]) == 0
        assert Decimal(report["refunds"]) == 0
        assert Decimal(report["net_sales"]) == 0
        assert report["sale_count"] == 0
        assert Decimal(summary["gross_sales"]) == 0
        assert Decimal(summary["payments_received"]) == 0
    await engine.dispose()


@pytest.mark.asyncio
async def test_cash_point_cannot_be_opened_by_two_cashiers():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, _cash_session, sale = await sale_fixture(db)
        point = await db.scalar(select(CashPoint).where(
            CashPoint.tenant_id == tenant.id, CashPoint.branch_id == branch.id, CashPoint.number == 1))
        second_user = User(email=f"cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="test",
                           full_name="Second cashier")
        db.add(second_user)
        await db.flush()
        with pytest.raises(ValueError, match="cash point 1 is already in use"):
            await open_cash_session(db, tenant.id, branch.id, point.id, second_user.id,
                                    Decimal("0"), "test-device")
        second_point = CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=2)
        db.add(second_point)
        await db.flush()
        second_session = await open_cash_session(
            db, tenant.id, branch.id, second_point.id, second_user.id, Decimal("0"), "test-device")
        with pytest.raises(ValueError, match="cash session belongs to another cashier"):
            await create_sale(db, tenant.id, {
                "branch_id": str(branch.id), "cash_session_id": second_session["cash_session_id"],
                "sold_by_user_id": str(user.id),
                "lines": [{"product_id": str(product.id), "quantity": "1", "unit_price": "10.00"}],
                "payments": [{"method": "cash", "amount": "10.00"}], "discount": "0",
            }, "test-device")
        with pytest.raises(ValueError, match="selected cash session belongs to another cashier"):
            await refund_sale(db, tenant.id, sale.id, {
                "reason": "Customer changed their mind",
                "lines": [{"product_id": str(product.id), "quantity": "1"}],
                "refund_method": "cash", "item_condition": "resellable",
                "cash_session_id": second_session["cash_session_id"],
                "refunded_by_user_id": str(user.id),
            }, "test-device")
    await engine.dispose()


@pytest.mark.asyncio
async def test_subscription_plan_sets_tenant_pos_capacity_without_overcommitting_active_points():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, _product, _cash_session, _sale = await sale_fixture(db)
        actor = CurrentActor(user.id, tenant.id, "platform_super_admin", set(), {}, {})
        plan = LicensePlan(name=f"Five POS {uuid.uuid4().hex}", description="", company_limit=1,
                           cash_point_limit=3, modules=[], amount=1000, currency="NGN")
        db.add(plan)
        await db.flush()
        updated = await assign_tenant_subscription_plan(
            tenant.id, PlatformTenantSubscriptionUpdate(license_plan_id=plan.id), actor, db)
        assert updated["cash_point_limit"] == 3
        assert tenant.cash_point_limit == 3
        assert tenant.license_plan_id == plan.id

        db.add(CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=2))
        await db.flush()
        lower_plan = LicensePlan(name=f"One POS {uuid.uuid4().hex}", description="", company_limit=1,
                                 cash_point_limit=1, modules=[], amount=1000, currency="NGN")
        db.add(lower_plan)
        await db.flush()
        with pytest.raises(HTTPException, match="allows 1 POS terminals, but this company already has 2"):
            await assign_tenant_subscription_plan(
                tenant.id, PlatformTenantSubscriptionUpdate(license_plan_id=lower_plan.id), actor, db)
    await engine.dispose()


@pytest.mark.asyncio
async def test_closing_a_pos_returns_a_session_summary_and_releases_the_terminal():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, _product, cash_session, _sale = await sale_fixture(db)
        summary = await close_cash_session(
            db, tenant.id, cash_session.id, user.id, Decimal("30.00"), "Counted by cashier", "test-device")
        assert summary["cash_point_number"] == 1
        assert summary["sales_count"] == 1
        assert Decimal(summary["gross_sales"]) == Decimal("30.00")
        assert Decimal(summary["net_sales"]) == Decimal("30.00")
        assert summary["payments_by_method"] == {"cash": "30.00"}
        assert Decimal(summary["expected_cash"]) == Decimal("30.00")
        assert Decimal(summary["variance"]) == Decimal("0.00")

        second_user = User(email=f"new-cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="test",
                           full_name="New cashier")
        db.add(second_user)
        await db.flush()
        point = await db.scalar(select(CashPoint).where(
            CashPoint.tenant_id == tenant.id, CashPoint.branch_id == branch.id, CashPoint.number == 1))
        reopened = await open_cash_session(
            db, tenant.id, branch.id, point.id, second_user.id, Decimal("500.00"), "test-device")
        assert reopened["cash_session_id"] != str(cash_session.id)
        assert reopened["cash_point_number"] == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_receipt_void_capability_follows_role_permissions():
    """Voiding is a capability (`pos.receipts.void`), not a name check."""
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, sale = await sale_fixture(db)
        roles = {role.name: role for role in (await db.scalars(select(Role))).all()}

        owner_membership = TenantMembership(tenant_id=tenant.id, user_id=user.id,
                                            role="owner", role_id=roles["owner"].id, active=True)
        db.add(owner_membership)
        await db.flush()
        owner_actor = CurrentActor(user.id, tenant.id, "owner", set(), {}, {})
        await assert_receipt_void_admin(db, owner_actor)  # must not raise

        cashier = User(email=f"c-{uuid.uuid4().hex[:8]}@example.test", password_hash="x",
                       full_name="Cashier")
        db.add(cashier)
        await db.flush()
        db.add(TenantMembership(tenant_id=tenant.id, user_id=cashier.id, role="cashier",
                                role_id=roles["cashier"].id, active=True))
        await db.flush()
        cashier_actor = CurrentActor(cashier.id, tenant.id, "cashier", set(), {}, {})
        with pytest.raises(HTTPException) as error:
            await assert_receipt_void_admin(db, cashier_actor)
        assert error.value.status_code == 403
    await engine.dispose()


@pytest.mark.asyncio
async def test_batch_write_off_reduces_stock_and_posts_balanced_expense_journal():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, _cash_session, _sale = await sale_fixture(db)
        result = await write_off_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id), "batch_number": "B-1",
            "quantity": "4", "condition": "expired", "reason": "Expired during stock count",
        }, user.id, "test-device")
        await db.commit()

        write_off = await db.get(InventoryWriteOff, uuid.UUID(result["write_off_id"]))
        balance = await db.scalar(select(StockBalance).where(
            StockBalance.tenant_id == tenant.id, StockBalance.branch_id == branch.id,
            StockBalance.product_id == product.id))
        batch = await db.scalar(select(ProductBatch).where(
            ProductBatch.tenant_id == tenant.id, ProductBatch.branch_id == branch.id,
            ProductBatch.product_id == product.id, ProductBatch.batch_number == "B-1"))
        journal_lines = (await db.scalars(select(JournalLine).join(
            JournalEntry, JournalEntry.id == JournalLine.journal_entry_id).where(
            JournalEntry.id == uuid.UUID(result["journal_entry_id"])))).all()
        audit_event = await db.scalar(select(AuditEvent).where(
            AuditEvent.action == "inventory.written_off", AuditEvent.entity_id == str(write_off.id)))

        assert write_off.amount == Decimal("20.00")
        # The fixture received 10 into B-1 and its own 3-unit sale consumed 3
        # via FEFO, so the write-off of 4 leaves 3 on the batch and balance.
        assert balance.quantity == Decimal("3.000")
        assert batch.quantity == Decimal("3.000")
        assert sum((line.debit for line in journal_lines), Decimal(0)) == Decimal("20.00")
        assert sum((line.credit for line in journal_lines), Decimal(0)) == Decimal("20.00")
        assert audit_event is not None
        assert audit_event.after_data["amount"] == "20.00"
    await engine.dispose()


@pytest.mark.asyncio
async def test_sale_tax_rate_must_match_an_approved_rate_when_configured():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, product, cash_session, _sale = await sale_fixture(db)
        point = await db.scalar(select(CashPoint).where(
            CashPoint.tenant_id == tenant.id, CashPoint.branch_id == branch.id, CashPoint.number == 1))
        second_point = CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=99)
        db.add(second_point)
        await db.flush()

        # No approved rates configured: charging tax is refused outright, so a
        # client cannot post an arbitrary VAT liability (M8 remediation).
        tax_session = CashSession(tenant_id=tenant.id, branch_id=branch.id,
                                  cash_point_id=second_point.id, operator_id=user.id,
                                  session_number=f"CS-{uuid.uuid4().hex[:12]}", opening_cash=0)
        db.add(tax_session)
        await db.flush()
        with pytest.raises(ValueError, match="no approved tax rates are configured"):
            await create_sale(db, tenant.id, {
                "branch_id": str(branch.id), "cash_session_id": str(tax_session.id),
                "sold_by_user_id": str(user.id),
                "lines": [{"product_id": str(product.id), "quantity": "1", "unit_price": "10.00"}],
                "payments": [{"method": "cash", "amount": "10.50"}],
                "tax_rate": "5",
            }, "test-device")

        # Once the tenant approves rates, only those rates may be used.
        db.add_all([
            TaxRate(tenant_id=tenant.id, name="VAT", rate=Decimal("7.5"), active=True),
            TaxRate(tenant_id=tenant.id, name="Zero", rate=Decimal("0"), active=True),
        ])
        await db.flush()
        approved_session = CashSession(tenant_id=tenant.id, branch_id=branch.id,
                                       cash_point_id=point.id, operator_id=user.id,
                                       session_number=f"CS-{uuid.uuid4().hex[:12]}", opening_cash=0)
        db.add(approved_session)
        await db.flush()
        with pytest.raises(ValueError, match="not an approved rate"):
            await create_sale(db, tenant.id, {
                "branch_id": str(branch.id), "cash_session_id": str(approved_session.id),
                "sold_by_user_id": str(user.id),
                "lines": [{"product_id": str(product.id), "quantity": "1", "unit_price": "10.00"}],
                "payments": [{"method": "cash", "amount": "10.00"}],
                "tax_rate": "5",
            }, "test-device")
        approved = await create_sale(db, tenant.id, {
            "branch_id": str(branch.id), "cash_session_id": str(approved_session.id),
            "sold_by_user_id": str(user.id),
            "lines": [{"product_id": str(product.id), "quantity": "1", "unit_price": "10.00"}],
            "payments": [{"method": "cash", "amount": "10.75"}],
            "tax_rate": "7.5",
        }, "test-device")
        approved_sale = await db.get(Sale, uuid.UUID(approved["sale_id"]))
        assert Decimal(approved_sale.tax_rate) == Decimal("7.5")
        assert Decimal(approved_sale.tax_amount) == Decimal("0.75")
    await engine.dispose()
