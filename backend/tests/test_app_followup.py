"""Behavioral regressions for the September application follow-up fixes."""

import json
import uuid
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401
from app.core.authorization import create_default_roles
from app.core.request_context import audit_actor_context, current_audit_actor
from app.core.security import current_actor, load_active_actor
from app.db.session import get_db
from app.models.accounting import Payable, Receivable
from app.models.base import Base
from app.models.clinical import Patient
from app.models.hospital import MedicationAdministration, Referral
from app.models.licensing import TenantModuleLicense
from app.models.organization import Branch, Employee, Tenant, TenantSettings
from app.models.purchasing import PurchaseOrder, Supplier
from app.models.security import ClinicalAccessEvent
from app.models.sync import SyncCommand, SyncDevice
from app.models.user import TenantMembership, User
from app.services import sync
from app.services.dashboard import staff_dashboard
from app.services.sync_authorization import authorize_sync_command


@pytest_asyncio.fixture
async def workspace():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            tenant = Tenant(name="Test", slug="followup")
            other = Tenant(name="Other", slug="other")
            user = User(email="owner@example.test", password_hash="unused", full_name="Owner")
            db.add_all([tenant, other, user])
            await db.flush()
            roles = await create_default_roles(db, tenant.id)
            a = Branch(tenant_id=tenant.id, code="A", name="A")
            b = Branch(tenant_id=tenant.id, code="B", name="B")
            membership = TenantMembership(tenant_id=tenant.id, user_id=user.id, role="owner", role_id=roles["owner"].id)
            device = SyncDevice(tenant_id=tenant.id, user_id=user.id, device_id="device", name="Test")
            db.add_all([a, b, membership, device, TenantSettings(
                tenant_id=tenant.id, enabled_modules=["store", "inventory", "hospital"],
            )])
            for module in ("store", "inventory", "hospital"):
                db.add(TenantModuleLicense(tenant_id=tenant.id, module=module, active=True,
                                          expires_at=datetime(2099, 1, 1)))
            await db.commit()
            yield SimpleNamespace(db=db, tenant=tenant, other=other, user=user,
                                  membership=membership, roles=roles, a=a, b=b, device=device)
    finally:
        await engine.dispose()


async def queued(w, kind="inventory.adjust", payload=None):
    command = SyncCommand(tenant_id=w.tenant.id, command_id=str(uuid.uuid4()),
                          device_id=w.device.device_id, command_type=kind,
                          payload=payload or {"branch_id": str(w.a.id)}, status="retrying")
    w.db.add(command)
    await w.db.commit()
    return command


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation", ["permission", "membership", "device", "user", "branch", "employee_branch"])
async def test_retries_stop_after_operator_access_changes(workspace, monkeypatch, revocation):
    w = workspace
    command = await queued(w)
    if revocation == "permission":
        w.membership.role, w.membership.role_id = "cashier", w.roles["cashier"].id
    elif revocation == "membership":
        w.membership.active = False
    elif revocation == "device":
        w.device.active = False
    elif revocation == "user":
        w.user.active = False
    elif revocation == "branch":
        w.membership.branch_ids = [str(w.b.id)]
    else:
        w.db.add(Employee(tenant_id=w.tenant.id, user_id=w.user.id, branch_id=w.b.id,
                          employee_number="E1", name="Owner", email="owner@example.test"))
    await w.db.commit()

    async def forbidden(*args, **kwargs):
        pytest.fail("revoked operator reached transaction execution")

    monkeypatch.setattr(sync, "execute_command", forbidden)
    status, _, error = await sync.process_command(w.db, command)
    assert status == "conflict" and error
    assert command.next_retry_at is None


@pytest.mark.asyncio
async def test_retry_uses_original_operator_and_restores_reviewer_audit_context(workspace, monkeypatch):
    w = workspace
    command = await queued(w, "sale.create", {"branch_id": str(w.a.id), "lines": [], "discount": "0.00",
                                             "sold_by_user_id": str(uuid.uuid4())})
    reviewer_id = uuid.uuid4()
    context = audit_actor_context.set(reviewer_id)

    async def execute(db, tenant_id, kind, payload, device_id):
        assert current_audit_actor() == w.user.id
        assert payload["sold_by_user_id"] == str(w.user.id)
        return {"ok": True}

    monkeypatch.setattr(sync, "execute_command", execute)
    try:
        assert (await sync.process_command(w.db, command))[0] == "accepted"
        assert current_audit_actor() == reviewer_id
    finally:
        audit_actor_context.reset(context)


@pytest.mark.asyncio
async def test_purchase_retry_cannot_use_a_decoy_branch(workspace):
    w = workspace
    supplier = Supplier(tenant_id=w.tenant.id, code="S", name="Supplier")
    w.db.add(supplier)
    await w.db.flush()
    order = PurchaseOrder(tenant_id=w.tenant.id, branch_id=w.b.id, supplier_id=supplier.id,
                          order_number="PO-1")
    w.db.add(order)
    w.membership.branch_ids = [str(w.a.id)]
    await w.db.commit()
    actor = await load_active_actor(w.db, w.user.id, w.tenant.id)
    with pytest.raises(HTTPException, match="branch access denied"):
        await authorize_sync_command(w.db, actor, "purchasing.receive",
                                     {"order_id": str(order.id), "branch_id": str(w.a.id)})
    with pytest.raises(HTTPException, match="branch access denied"):
        await authorize_sync_command(w.db, actor, "inventory.transfer",
                                     {"source_branch_id": str(w.a.id), "destination_branch_id": str(w.b.id)})


@pytest.mark.asyncio
async def test_finance_dashboard_includes_remaining_partial_balances_and_excludes_other_tenants(workspace):
    w = workspace
    for model, paid_column in ((Payable, "paid_amount"), (Receivable, "received_amount")):
        for tenant, status, paid in ((w.tenant, "open", 0), (w.tenant, "partially_paid", 40),
                                     (w.tenant, "paid", 100), (w.other, "open", 0)):
            w.db.add(model(tenant_id=tenant.id, reference=str(uuid.uuid4()), description="Test",
                           amount=100, status=status, **{paid_column: paid}))
    await w.db.commit()
    result = await staff_dashboard(w.db, w.tenant.id, w.user.id, "accountant", set())
    amounts = {item["label"]: Decimal(item["value"]) for item in result["metrics"]}
    assert amounts["Open payables"] == amounts["Open receivables"] == 160


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["medication", "referral"])
async def test_sensitive_worklists_require_purpose_and_commit_per_patient_access_events(workspace, kind):
    from app.api.hospital import router

    w = workspace
    patient = Patient(tenant_id=w.tenant.id, patient_number="P1", full_name="Patient")
    outsider = Patient(tenant_id=w.other.id, patient_number="P2", full_name="Other patient")
    w.db.add_all([patient, outsider])
    await w.db.flush()
    for target in (patient, patient, outsider):
        if kind == "medication":
            row = MedicationAdministration(tenant_id=target.tenant_id, patient_id=target.id,
                medication_name="Test", dose="One", scheduled_at=datetime(2026, 9, 10))
        else:
            row = Referral(tenant_id=target.tenant_id, patient_id=target.id, referred_by=w.user.id,
                           referred_to="Test clinic", reason="Review")
        w.db.add(row)
    await w.db.commit()
    app = FastAPI()
    app.include_router(router)
    actor = await load_active_actor(w.db, w.user.id, w.tenant.id)
    membership_id, cashier_role_id = w.membership.id, w.roles["cashier"].id
    app.dependency_overrides[current_actor] = lambda: actor
    app.dependency_overrides[get_db] = lambda: w.db
    path = "/hospital/medications/administrations" if kind == "medication" else "/hospital/clinical/referrals"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get(path)).status_code == 422
        assert (await client.get(path, params={"purpose": "   "})).status_code == 422
        result = await client.get(path, params={"purpose": "care coordination"})
        assert result.status_code == 200, result.text
        assert len(result.json()) == 2
        events = (await w.db.scalars(select(ClinicalAccessEvent))).all()
        assert len(events) == 1
        assert events[0].patient_id == patient.id
        assert events[0].actor_id == w.user.id
        assert events[0].purpose == "care coordination"
        assert "notes" in json.loads(events[0].fields_accessed)
        # An access event must survive a subsequent request rollback.
        await w.db.rollback()
        assert len((await w.db.scalars(select(ClinicalAccessEvent))).all()) == 1
        membership = await w.db.get(TenantMembership, membership_id)
        membership.role, membership.role_id = "cashier", cashier_role_id
        await w.db.commit()
        assert (await client.get(path, params={"purpose": "care coordination"})).status_code == 403
