"""POS credit: walk-in receivables, creditors list, till-level settlements.

Credit without a named buyer lands on one canonical "Unknown customer" per
tenant. Repayments (full or part) flow through the accounting module's
settlement so the ledger (Dr cash / Cr accounts receivable) is identical to
a repayment recorded from the accounting workspace.
"""
import uuid
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables for the test schema
from app.models.accounting import Account, FiscalPeriod, JournalEntry, JournalLine, Receivable
from app.models.base import Base
from app.models.catalog import Product
from app.models.organization import Branch, Tenant
from app.models.sales import CashPoint, CashSession
from app.models.store import Customer
from app.models.user import User
from app.services.inventory import adjust_stock
from app.services.pos import create_sale, credit_accounts, settle_pos_credit


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def credit_sale_fixture(db, *, method="credit", amount="30.00", customer=True,
                              total="30.00"):
    tenant = Tenant(name="Credit Tenant", slug=f"credit-{uuid.uuid4().hex[:8]}")
    user = User(email=f"cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="test",
                full_name="Cashier")
    db.add_all([tenant, user])
    await db.flush()
    branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
    product = Product(tenant_id=tenant.id, sku="SKU-C", name="Credit item",
                      selling_price=Decimal("10.00"), cost_price=Decimal("5.00"),
                      pos_enabled=True)
    db.add_all([branch, product])
    await db.flush()
    named_customer = None
    if customer:
        named_customer = Customer(tenant_id=tenant.id,
                                  customer_number=f"CUS-{uuid.uuid4().hex[:6]}",
                                  name="Ada Buyer")
        db.add(named_customer)
        await db.flush()
    cash_point = CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=1)
    db.add(cash_point)
    await db.flush()
    await adjust_stock(db, tenant.id, {
        "branch_id": str(branch.id), "product_id": str(product.id),
        "quantity": "50", "movement_type": "receive", "batch_number": "B-1",
        "expiry_date": "2030-01-01", "unit_cost": "5.00",
    }, "test-device")
    session = CashSession(tenant_id=tenant.id, branch_id=branch.id,
                          cash_point_id=cash_point.id, operator_id=user.id,
                          session_number=f"CS-{uuid.uuid4().hex[:12]}", opening_cash=0)
    db.add(session)
    db.add(FiscalPeriod(tenant_id=tenant.id, name="FY2026",
                        starts_on=date(date.today().year, 1, 1),
                        ends_on=date(date.today().year, 12, 31), status="open"))
    await db.flush()
    payload = {
        "branch_id": str(branch.id), "cash_session_id": str(session.id),
        "sold_by_user_id": str(user.id),
        "lines": [{"product_id": str(product.id), "quantity": "3", "unit_price": "10.00"}],
        "payments": [{"method": method, "amount": amount}],
    }
    if customer:
        payload["customer_id"] = str(named_customer.id)
    result = await create_sale(db, tenant.id, payload, "test-device")
    await db.commit()
    return tenant, branch, named_customer, result


@pytest.mark.asyncio
async def test_walkin_credit_lands_on_unknown_customer_without_loyalty():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, _, _, first = await credit_sale_fixture(db, customer=False)
        # A second walk-in credit sale must reuse the same bucket customer.
        branch = await db.scalar(select(Branch).where(Branch.tenant_id == tenant.id))
        session = await db.scalar(select(CashSession).where(CashSession.tenant_id == tenant.id))
        product = await db.scalar(select(Product).where(Product.tenant_id == tenant.id))
        await create_sale(db, tenant.id, {
            "branch_id": str(branch.id), "cash_session_id": str(session.id),
            "sold_by_user_id": str(session.operator_id),
            "lines": [{"product_id": str(product.id), "quantity": "1", "unit_price": "10.00"}],
            "payments": [{"method": "credit", "amount": "10.00"}],
        }, "test-device")
        await db.commit()

        walkins = (await db.scalars(select(Customer).where(
            Customer.tenant_id == tenant.id,
            Customer.customer_number == "WALKIN"))).all()
        assert len(walkins) == 1 and walkins[0].name == "Unknown customer"

        receivables = (await db.scalars(select(Receivable).where(
            Receivable.tenant_id == tenant.id))).all()
        assert len(receivables) == 2
        assert all(r.customer_id == walkins[0].id for r in receivables)
        assert all(r.source_type == "pos_credit_sale" for r in receivables)
    await engine.dispose()


@pytest.mark.asyncio
async def test_credit_accounts_groups_and_excludes_paid():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, _, _, result = await credit_sale_fixture(db, amount="30.00")
        receivable = await db.scalar(select(Receivable).where(
            Receivable.tenant_id == tenant.id))
        user_id = (await db.scalar(select(CashSession).where(
            CashSession.tenant_id == tenant.id))).operator_id

        overview = await credit_accounts(db, tenant.id)
        assert len(overview["accounts"]) == 1
        account = overview["accounts"][0]
        assert account["customer_name"] == "Ada Buyer"
        assert account["total_owed"] == "30.00"
        assert account["lifetime_credited"] == "30.00"
        assert account["lifetime_repaid"] == "0.00"
        assert account["last_payment"] is None
        assert account["documents"][0]["reference"] == result["receipt_number"]
        assert account["documents"][0]["status"] == "open"
        assert account["documents"][0]["payments"] == []
        assert overview["totals"]["outstanding"] == "30.00"
        assert overview["totals"]["credited"] == "30.00"
        assert overview["totals"]["repaid"] == "0.00"
        assert overview["totals"]["creditors"] == 1
        assert overview["totals"]["documents"] == 1
        assert overview["recent_payments"] == []

        # Partial settlement keeps the customer listed for the remainder.
        await settle_pos_credit(db, tenant.id, {
            "receivable_id": receivable.id, "amount": "12.00",
            "method": "cash", "reference": f"PAY-{uuid.uuid4().hex[:8]}",
        }, user_id, "test-device")
        await db.commit()
        overview = await credit_accounts(db, tenant.id)
        account = overview["accounts"][0]
        assert account["total_owed"] == "18.00"
        assert account["lifetime_repaid"] == "12.00"
        assert account["last_payment"] == date.today().isoformat()
        document = account["documents"][0]
        assert document["outstanding"] == "18.00"
        assert document["status"] == "partially_paid"
        assert len(document["payments"]) == 1
        assert document["payments"][0]["amount"] == "12.00"
        assert document["payments"][0]["method"] == "Cash"
        assert overview["totals"]["outstanding"] == "18.00"
        assert overview["totals"]["repaid"] == "12.00"
        assert len(overview["recent_payments"]) == 1
        assert overview["recent_payments"][0]["amount"] == "12.00"
        assert overview["recent_payments"][0]["customer_name"] == "Ada Buyer"
        assert overview["recent_payments"][0]["document_status"] == "partially_paid"

        # Full settlement removes them from the creditors list, but the
        # history and lifetime totals survive.
        await settle_pos_credit(db, tenant.id, {
            "receivable_id": receivable.id,
            "method": "cash", "reference": f"PAY-{uuid.uuid4().hex[:8]}",
        }, user_id, "test-device")
        await db.commit()
        overview = await credit_accounts(db, tenant.id)
        assert overview["accounts"] == []
        assert overview["totals"]["outstanding"] == "0.00"
        assert overview["totals"]["repaid"] == "30.00"
        assert overview["totals"]["creditors"] == 0
        assert len(overview["recent_payments"]) == 2
        assert overview["recent_payments"][0]["document_status"] == "paid"
    await engine.dispose()


@pytest.mark.asyncio
async def test_credit_accounts_lifetime_totals_span_paid_documents():
    """A settled document still counts toward a debtor's lifetime figures."""
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, _, customer, _ = await credit_sale_fixture(db, amount="30.00")
        receivable = await db.scalar(select(Receivable).where(
            Receivable.tenant_id == tenant.id))
        session = await db.scalar(select(CashSession).where(
            CashSession.tenant_id == tenant.id))
        product = await db.scalar(select(Product).where(Product.tenant_id == tenant.id))
        user_id = session.operator_id

        await settle_pos_credit(db, tenant.id, {
            "receivable_id": receivable.id,
            "method": "cash", "reference": f"PAY-{uuid.uuid4().hex[:8]}",
        }, user_id, "test-device")
        # A second credit sale for the same customer, only partly repaid.
        await create_sale(db, tenant.id, {
            "branch_id": str(session.branch_id), "cash_session_id": str(session.id),
            "sold_by_user_id": user_id, "customer_id": str(customer.id),
            "lines": [{"product_id": str(product.id), "quantity": "1", "unit_price": "10.00"}],
            "payments": [{"method": "credit", "amount": "10.00"}],
        }, "test-device")
        await db.commit()

        overview = await credit_accounts(db, tenant.id)
        assert len(overview["accounts"]) == 1
        account = overview["accounts"][0]
        assert account["total_owed"] == "10.00"
        assert account["lifetime_credited"] == "40.00"
        assert account["lifetime_repaid"] == "30.00"
        assert account["last_payment"] == date.today().isoformat()
        assert len(account["documents"]) == 1
        assert overview["totals"]["credited"] == "40.00"
        assert overview["totals"]["repaid"] == "30.00"
        assert overview["totals"]["outstanding"] == "10.00"
        assert overview["totals"]["documents"] == 1
        # The repayment against the paid document is still in the history.
        assert len(overview["recent_payments"]) == 1
    await engine.dispose()


@pytest.mark.asyncio
async def test_settlement_posts_cash_against_receivable():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, _, _, _ = await credit_sale_fixture(db, amount="30.00")
        receivable = await db.scalar(select(Receivable).where(
            Receivable.tenant_id == tenant.id))
        user_id = (await db.scalar(select(CashSession).where(
            CashSession.tenant_id == tenant.id))).operator_id

        result = await settle_pos_credit(db, tenant.id, {
            "receivable_id": receivable.id, "amount": "10.00",
            "method": "cash", "reference": f"PAY-{uuid.uuid4().hex[:8]}",
        }, user_id, "test-device")
        await db.commit()

        assert result["status"] == "partially_paid"
        assert result["outstanding"] == "20.00"
        journal = await db.get(JournalEntry, uuid.UUID(result["journal_entry_id"]))
        assert journal.reference_type == "receivable_settlement"
        lines = (await db.execute(select(JournalLine, Account.code).join(
            Account, Account.id == JournalLine.account_id).where(
            JournalLine.journal_entry_id == journal.id))).all()
        assert sum(Decimal(line.debit) for line, _ in lines) == Decimal("10.00")
        assert sum(Decimal(line.credit) for line, _ in lines) == Decimal("10.00")
        # Dr cash (1000) / Cr accounts receivable (1100).
        codes_by_side = {(line.account_id, "debit" if line.debit else "credit"): code
                         for line, code in lines}
        assert "1000" in codes_by_side.values() and "1100" in codes_by_side.values()
        assert Decimal(receivable.received_amount) == Decimal("10.00")
    await engine.dispose()


@pytest.mark.asyncio
async def test_settlement_guards_overpayment_and_duplicate_reference():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, _, _, _ = await credit_sale_fixture(db, amount="30.00")
        receivable = await db.scalar(select(Receivable).where(
            Receivable.tenant_id == tenant.id))
        user_id = (await db.scalar(select(CashSession).where(
            CashSession.tenant_id == tenant.id))).operator_id

        with pytest.raises(ValueError, match="between 0 and"):
            await settle_pos_credit(db, tenant.id, {
                "receivable_id": receivable.id, "amount": "99.00",
                "method": "cash", "reference": f"PAY-{uuid.uuid4().hex[:8]}",
            }, user_id, "test-device")

        reference = f"PAY-{uuid.uuid4().hex[:8]}"
        await settle_pos_credit(db, tenant.id, {
            "receivable_id": receivable.id, "amount": "5.00",
            "method": "cash", "reference": reference,
        }, user_id, "test-device")
        await db.commit()
        with pytest.raises(ValueError, match="already been allocated"):
            await settle_pos_credit(db, tenant.id, {
                "receivable_id": receivable.id, "amount": "5.00",
                "method": "cash", "reference": reference,
            }, user_id, "test-device")
        await db.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_settle_route_wiring_passes_every_argument():
    """Regression: the route must hand the service its full signature."""
    import httpx

    from app.core.security import CurrentActor, current_actor
    from app.db.session import get_db
    from app.main import app

    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, _, _, _ = await credit_sale_fixture(db, amount="30.00")
        branch = await db.scalar(select(Branch).where(Branch.tenant_id == tenant.id))
        actor = CurrentActor(user_id=uuid.uuid4(), tenant_id=tenant.id, role="owner",
                             branch_ids={branch.id}, attributes={}, membership_attributes={})

        async def override_db():
            yield db

        async def override_actor():
            return actor

        import app.api.pos as pos_api

        captured: dict = {}

        async def fake_authorize(*args, **kwargs):
            return None

        async def fake_settle(db, tenant_id, payload, user_id, device_id):
            captured.update(tenant_id=tenant_id, payload=payload, user_id=user_id,
                            device_id=device_id)
            return {"receivable_id": payload["receivable_id"], "status": "paid",
                    "paid": "30.00", "outstanding": "0.00", "journal_entry_id": "j"}

        saved = [(pos_api, name, getattr(pos_api, name))
                 for name in ("authorize", "settle_pos_credit")]
        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[current_actor] = override_actor
        try:
            pos_api.authorize = fake_authorize
            pos_api.settle_pos_credit = fake_settle
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
                response = await client.post("/api/v1/pos/credit/settle", json={
                    "receivable_id": str(uuid.uuid4()), "method": "cash",
                    "reference": "PAY-WIRE-TEST-0001",
                })
            assert response.status_code == 200, response.text
            assert captured["user_id"] == actor.user_id
            assert captured["device_id"] == str(actor.user_id)
            assert captured["payload"]["amount"] is None  # None = full outstanding
        finally:
            for module, name, original in saved:
                setattr(module, name, original)
            app.dependency_overrides.pop(get_db, None)
            app.dependency_overrides.pop(current_actor, None)
    await engine.dispose()
