"""Isolated audit reproductions. Assertions describe observed defects, not desired behavior."""
import asyncio
import json
import uuid
from datetime import datetime
from decimal import Decimal

from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.main import app
from app.db.session import get_db
from app.core.authorization import create_default_roles
from app.core.config import settings
from app.core.security import issue_token_pair
from app.models.base import Base
from app.models.organization import Tenant, Branch, TenantSettings
from app.models.user import User, TenantMembership
from app.models.catalog import Product
from app.models.clinical import Patient, Encounter, DispenseLine
from app.models.accounting import Receivable
from app.models.inventory import StockBalance, ProductBatch
from app.services.inventory import adjust_stock, transfer_stock
from app.services.clinical import create_prescription, create_pharmacy_invoice, pay_pharmacy_invoice, dispense_prescription

async def main():
    settings.redis_url = ""
    settings.allowed_hosts = "*"
    settings.rate_limit_per_minute = 10000
    settings.auth_rate_limit_per_minute = 10000
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    results = {}
    async with sessions() as db:
        tenant = Tenant(name="Audit only", slug="audit-only", licensed_modules=["inventory", "store", "pharmacy", "hospital"])
        other = Tenant(name="Other audit tenant", slug="audit-other")
        user = User(email="audit@example.test", full_name="Audit Owner", password_hash="unused")
        db.add_all([tenant, other, user])
        await db.flush()
        roles = await create_default_roles(db, tenant.id)
        member = TenantMembership(tenant_id=tenant.id, user_id=user.id, role="owner", role_id=roles["owner"].id)
        db.add(member)
        db.add(TenantSettings(tenant_id=tenant.id, enabled_modules=["inventory", "store", "pharmacy", "hospital"]))
        source = Branch(tenant_id=tenant.id, name="Source", code="SRC")
        dest = Branch(tenant_id=tenant.id, name="Destination", code="DST")
        allowed = Branch(tenant_id=tenant.id, name="Allowed", code="OK")
        product = Product(tenant_id=tenant.id, sku="AUDIT", name="Audit item", cost_price=Decimal("5"), selling_price=Decimal("10"))
        db.add_all([source, dest, allowed, product])
        await db.commit()
        async def override_db():
            yield db
        app.dependency_overrides[get_db] = override_db
        token = issue_token_pair(member, user.id)["access_token"]
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://localhost", headers={"Authorization": f"Bearer {token}"}) as client:
            role_response = await client.post("/api/v1/auth/roles", json={"name": "platform_super_admin", "is_global": False, "permission_codes": []})
            assert role_response.status_code == 200, role_response.text
            role_id = role_response.json()["id"]
            changed = await client.put(f"/api/v1/auth/memberships/{user.id}", json={"role_id": role_id})
            assert changed.status_code == 200, changed.text
            platform = await client.get("/api/v1/platform/tenants")
            assert platform.status_code == 200, platform.text
            assert str(other.id) in platform.text
            results["role_escalation"] = {"create_role": role_response.status_code, "assign_self": changed.status_code, "list_all_platform_tenants": platform.status_code, "other_tenant_visible": True}
            member.role, member.role_id = "owner", roles["owner"].id
            member.branch_ids = [str(allowed.id)]
            await db.commit()
            await adjust_stock(db, tenant.id, {"branch_id": str(source.id), "product_id": str(product.id), "quantity": "10"}, "audit")
            await db.commit()
            payload = {"source_branch_id": str(source.id), "destination_branch_id": str(dest.id), "lines": [{"product_id": str(product.id), "quantity": "3"}]}
            direct = await client.post("/api/v1/inventory/transfers", json=payload)
            assert direct.status_code == 403, direct.text
            device = await client.post("/api/v1/sync/devices", json={"device_id": "audit-browser", "name": "Audit Browser", "platform": "web"})
            assert device.status_code == 200, device.text
            sync = await client.post("/api/v1/sync/push", json={"tenant_id": str(tenant.id), "commands": [{"command_id": "audit-transfer-001", "device_id": "audit-browser", "command_type": "inventory.transfer", "payload": payload}]})
            assert sync.status_code == 200 and sync.json()[0]["status"] == "accepted", sync.text
            balances = (await db.scalars(select(StockBalance).where(StockBalance.product_id == product.id))).all()
            quantities = {str(row.branch_id): str(row.quantity) for row in balances}
            assert Decimal(quantities[str(source.id)]) == 13
            assert Decimal(quantities[str(dest.id)]) == 3
            results["transfer_and_scope"] = {"direct_route": direct.status_code, "sync_status": sync.json()[0]["status"], "source_before": "10", "source_after": quantities[str(source.id)], "destination_after": quantities[str(dest.id)]}

        patient = Patient(tenant_id=tenant.id, patient_number="AUDIT-P", full_name="Synthetic Patient")
        expired = Product(tenant_id=tenant.id, sku="EXPIRED", name="Synthetic medicine", cost_price=Decimal("5"), selling_price=Decimal("10"), controlled=False)
        db.add_all([patient, expired])
        await db.flush()
        encounter = Encounter(tenant_id=tenant.id, patient_id=patient.id, provider_id=user.id, branch_id=source.id)
        db.add(encounter)
        await db.flush()
        await adjust_stock(db, tenant.id, {"branch_id": str(source.id), "product_id": str(expired.id), "quantity": "10", "batch_number": "OLD", "expiry_date": "2020-01-01"}, "audit")
        prescription = await create_prescription(db, tenant.id, user.id, {"patient_id": str(patient.id), "encounter_id": str(encounter.id), "lines": [{"product_id": str(expired.id), "quantity": "2", "dosage": "one", "frequency": "daily"}]}, "audit")
        invoice = await create_pharmacy_invoice(db, tenant.id, {"patient_id": str(patient.id), "prescription_id": str(prescription.id), "description": "Synthetic invoice", "amount": "100"}, "audit")
        await pay_pharmacy_invoice(db, tenant.id, invoice.id, Decimal("40"), "audit")
        await db.commit()
        await pay_pharmacy_invoice(db, tenant.id, invoice.id, Decimal("60"), "audit")
        await db.commit()
        receivable = await db.scalar(select(Receivable).where(Receivable.source_id == invoice.id))
        assert invoice.paid_amount == 100 and receivable.received_amount == 40
        results["partial_payments"] = {"invoice_paid": str(invoice.paid_amount), "receivable_received": str(receivable.received_amount), "receivable_status": receivable.status}
        dispense = await dispense_prescription(db, tenant.id, user.id, {"prescription_id": str(prescription.id), "branch_id": str(source.id), "lines": [{"product_id": str(expired.id), "quantity": "2"}, {"product_id": str(expired.id), "quantity": "2"}]}, "audit")
        await db.commit()
        lines = (await db.scalars(select(DispenseLine).where(DispenseLine.dispense_id == dispense.id))).all()
        batch = await db.scalar(select(ProductBatch).where(ProductBatch.product_id == expired.id))
        assert sum(line.quantity for line in lines) == 4
        assert batch.quantity == 10
        results["dispensing"] = {"prescribed": "2", "dispensed": str(sum(line.quantity for line in lines)), "only_stock_expired": True, "expired_batch_unchanged": str(batch.quantity), "allocations": [line.batch_number for line in lines]}

        fresh = Product(tenant_id=tenant.id, sku="DATED", name="Dated batch", cost_price=Decimal("5"), selling_price=Decimal("10"))
        db.add(fresh)
        await db.flush()
        await adjust_stock(db, tenant.id, {"branch_id": str(source.id), "product_id": str(fresh.id), "quantity": "10", "batch_number": "FRESH", "expiry_date": "2099-01-01"}, "audit")
        await db.commit()
        try:
            await transfer_stock(db, tenant.id, {"source_branch_id": str(source.id), "destination_branch_id": str(dest.id), "lines": [{"product_id": str(fresh.id), "quantity": "2"}]}, "audit")
        except TypeError as exc:
            results["dated_transfer"] = str(exc)
            await db.rollback()
        else:
            raise AssertionError("expected dated-batch transfer failure")
    app.dependency_overrides.clear()
    await engine.dispose()
    print(json.dumps(results, indent=2))

asyncio.run(main())
