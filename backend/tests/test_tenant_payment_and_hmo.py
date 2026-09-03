import sys
import uuid
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

sys.path.insert(0, ".")

from app.models.clinical import InsuranceClaim
from app.models.base import Base
from app.models.organization import Tenant
from app.services.clinical import create_insurance_claim, update_insurance_claim
from app.services.tenant_secret_crypto import decrypt_tenant_secret, encrypt_tenant_secret
from app import models as _models  # noqa: F401 - registers every table for the test schema


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def test_tenant_gateway_secret_round_trip_is_not_plaintext():
    value = "sk_test_tenant_only"
    encrypted = encrypt_tenant_secret(value)
    assert encrypted != value
    assert decrypt_tenant_secret(encrypted) == value


@pytest.mark.asyncio
async def test_hmo_claim_requires_remittance_evidence_and_records_settlement():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="HMO Tenant", slug=f"hmo-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        # The claim service validates its patient ownership before lifecycle work.
        from app.models.clinical import Patient
        patient = Patient(tenant_id=tenant.id, patient_number="HMO-001", full_name="HMO Patient")
        db.add(patient)
        await db.flush()
        claim = await create_insurance_claim(db, tenant.id, {
            "patient_id": str(patient.id), "insurer_name": "Example HMO",
            "member_number": "MEM-001", "amount": "500.00",
        }, "test-device")
        claim = await update_insurance_claim(
            db, tenant.id, claim.id, "approved", None, "test-device",
            approved_amount=Decimal("450.00"))
        assert claim.approved_amount == Decimal("450.00")
        with pytest.raises(ValueError, match="remittance reference"):
            await update_insurance_claim(db, tenant.id, claim.id, "paid", None, "test-device")
        claim = await update_insurance_claim(
            db, tenant.id, claim.id, "paid", "Remittance matched", "test-device",
            settled_amount=Decimal("450.00"), remittance_reference="HMO-REM-001")
        await db.commit()
        stored = await db.scalar(select(InsuranceClaim).where(InsuranceClaim.id == claim.id))
        assert stored and stored.status == "paid"
        assert stored.settled_amount == Decimal("450.00")
        assert stored.remittance_reference == "HMO-REM-001"
    await engine.dispose()
