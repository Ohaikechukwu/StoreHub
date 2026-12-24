"""Gift cards: issue liability, POS redemption, zero-balance void rule."""

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401
from app.models.accounting import Account, FiscalPeriod, JournalEntry, JournalLine
from app.models.base import Base
from app.models.catalog import Product
from app.models.licensing import TenantModuleLicense
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.sales import CashPoint, CashSession, GiftCard
from app.models.user import User
from app.services.gift_cards import (issue_gift_card, list_gift_cards,
                                     redeem_gift_cards_for_sale, void_gift_card)
from app.services.inventory import adjust_stock
from app.services.pos import create_sale


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        tenant = Tenant(name="Gift Tenant", slug=f"gc-{uuid.uuid4().hex[:8]}")
        user = User(email=f"cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="t",
                    full_name="Cashier")
        db.add_all([tenant, user])
        await db.flush()
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["store"]))
        db.add(TenantModuleLicense(tenant_id=tenant.id, module="store", active=True,
                                   expires_at=datetime(2099, 1, 1, tzinfo=timezone.utc)))
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        product = Product(tenant_id=tenant.id, sku="SKU-G", name="Small item",
                          selling_price=Decimal("30.00"), cost_price=Decimal("12.00"),
                          pos_enabled=True)
        db.add_all([branch, product])
        await db.flush()
        db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                            starts_on=date(date.today().year, 1, 1),
                            ends_on=date(date.today().year, 12, 31), status="open"))
        for code, name, kind in [("1100", "Cash at bank", "asset"), ("1200", "Inventory", "asset"),
                                 ("2210", "Gift card liability", "liability")]:
            db.add(Account(tenant_id=tenant.id, code=code, name=name, account_type=kind))
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id),
            "quantity": "50", "movement_type": "receive", "batch_number": "B-1",
            "unit_cost": "12.00",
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
async def test_issue_posts_cash_in_and_liability_out(workspace):
    db, tenant, user, branch, product, session = workspace
    result = await issue_gift_card(db, tenant.id, {
        "initial_amount": "500.00", "note": "Birthday gift",
    }, user.id, "test-device")
    await db.commit()
    assert result["code"].startswith("GC-")
    journal = (await db.scalars(select(JournalEntry).where(
        JournalEntry.tenant_id == tenant.id,
        JournalEntry.reference_type == "gift_card_issue"))).one()
    lines = {row.code: row for row in (await db.execute(
        select(Account.code, JournalLine.debit, JournalLine.credit)
        .join(JournalLine, JournalLine.account_id == Account.id)
        .where(JournalLine.journal_entry_id == journal.id))).all()}
    assert Decimal(lines["1100"].debit) == Decimal("500.00")
    assert Decimal(lines["2210"].credit) == Decimal("500.00")


@pytest.mark.asyncio
async def test_redeem_at_pos_clears_the_liability(workspace):
    db, tenant, user, branch, product, session = workspace
    card = await issue_gift_card(db, tenant.id, {"initial_amount": "100.00"}, user.id, "test-device")
    sale = await create_sale(db, tenant.id, {
        "branch_id": str(branch.id), "cash_session_id": str(session.id),
        "sold_by_user_id": str(user.id),
        "lines": [{"product_id": str(product.id), "quantity": "3", "unit_price": "30.00"}],
        "payments": [{"method": "gift_card", "amount": "90.00", "reference": card["code"]}],
    }, "test-device")
    await db.commit()
    stored_card = (await db.scalars(select(GiftCard).where(
        GiftCard.tenant_id == tenant.id, GiftCard.code == card["code"]))).one()
    assert Decimal(stored_card.balance) == Decimal("10.00")
    assert Decimal(sale["total"]) == Decimal("90.00")


@pytest.mark.asyncio
async def test_short_cards_and_unknown_codes_rollback_the_sale(workspace):
    db, tenant, user, branch, product, session = workspace
    card = await issue_gift_card(db, tenant.id, {"initial_amount": "50.00"}, user.id, "test-device")
    with pytest.raises(ValueError, match="short of"):
        await create_sale(db, tenant.id, {
            "branch_id": str(branch.id), "cash_session_id": str(session.id),
            "sold_by_user_id": str(user.id),
            "lines": [{"product_id": str(product.id), "quantity": "2", "unit_price": "30.00"}],
            "payments": [{"method": "gift_card", "amount": "60.00", "reference": card["code"]}],
        }, "test-device")
    with pytest.raises(ValueError, match="does not exist"):
        await create_sale(db, tenant.id, {
            "branch_id": str(branch.id), "cash_session_id": str(session.id),
            "sold_by_user_id": str(user.id),
            "lines": [{"product_id": str(product.id), "quantity": "1", "unit_price": "30.00"}],
            "payments": [{"method": "gift_card", "amount": "30.00", "reference": "GC-NOPE"}],
        }, "test-device")
    await db.commit()
    stored_card = (await db.scalars(select(GiftCard).where(
        GiftCard.tenant_id == tenant.id, GiftCard.code == card["code"]))).one()
    assert Decimal(stored_card.balance) == Decimal("50.00")  # untouched by failed sales


@pytest.mark.asyncio
async def test_expired_card_refuses_tender_and_void_requires_zero_balance(workspace):
    db, tenant, user, branch, product, session = workspace
    card = await issue_gift_card(db, tenant.id, {
        "initial_amount": "60.00",
        "expires_at": datetime.now(timezone.utc) - timedelta(days=1),
    }, user.id, "test-device")
    card_obj = await db.get(GiftCard, uuid.UUID(card["gift_card_id"]))
    with pytest.raises(ValueError, match="expired"):
        await redeem_gift_cards_for_sale(db, tenant.id, [
            {"method": "gift_card", "amount": "30.00", "reference": card["code"]},
        ], uuid.uuid4(), "test-device")
    with pytest.raises(ValueError, match="refund it to the customer"):
        await void_gift_card(db, tenant.id, card_obj.id, user.id, "test-device")
    card_obj.balance = Decimal("0")
    await db.commit()
    voided = await void_gift_card(db, tenant.id, card_obj.id, user.id, "test-device")
    assert voided["status"] == "voided"
    listed = await list_gift_cards(db, tenant.id, include_voided=False)
    assert listed == []
