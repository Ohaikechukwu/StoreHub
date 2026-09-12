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


@pytest.mark.asyncio
async def test_claim_settlement_posts_hmo_clearing_and_write_off_respects_headroom():
    """Non-pharmacy claim settlements must enter the ledger (H3 remediation)."""
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="HMO Ledger Tenant", slug=f"hmol-{uuid.uuid4().hex[:8]}")
        db.add(tenant)
        await db.flush()
        from app.models.accounting import Account, JournalEntry, JournalLine
        from app.models.clinical import Patient
        from app.services.clinical import write_off_claim
        patient = Patient(tenant_id=tenant.id, patient_number="HMO-002", full_name="Ledger Patient")
        db.add(patient)
        await db.flush()
        claim = await create_insurance_claim(db, tenant.id, {
            "patient_id": str(patient.id), "insurer_name": "Ledger HMO",
            "member_number": "MEM-002", "amount": "500.00",
        }, "test-device")
        await update_insurance_claim(db, tenant.id, claim.id, "approved", None, "test-device",
                                     approved_amount=Decimal("450.00"))
        await update_insurance_claim(db, tenant.id, claim.id, "paid", None, "test-device",
                                     settled_amount=Decimal("450.00"),
                                     remittance_reference="HMO-REM-002")
        await db.commit()

        settlement_entry = await db.scalar(select(JournalEntry).where(
            JournalEntry.tenant_id == tenant.id,
            JournalEntry.reference_type == "insurance_claim_settlement",
            JournalEntry.reference_id == claim.id))
        assert settlement_entry is not None
        lines = (await db.scalars(select(JournalLine).where(
            JournalLine.journal_entry_id == settlement_entry.id))).all()
        clearing = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "1020"))
        receivable = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "1100"))
        debit_line = next(line for line in lines if line.debit > 0)
        credit_line = next(line for line in lines if line.credit > 0)
        assert debit_line.account_id == clearing.id and debit_line.debit == Decimal("450.00")
        assert credit_line.account_id == receivable.id and credit_line.credit == Decimal("450.00")

        # Only the unsettled remainder (500 - 450) may be written off.
        with pytest.raises(ValueError, match="exceeds the uncollected claim balance"):
            await write_off_claim(db, tenant.id, claim.id, {
                "amount": "60.00", "reason": "Insurer insolvent"}, "test-device")
        result = await write_off_claim(db, tenant.id, claim.id, {
            "amount": "50.00", "reason": "Insurer insolvent"}, "test-device")
        await db.commit()
        assert result["total_written_off"] == Decimal("50.00")
        write_off_entry = await db.scalar(select(JournalEntry).where(
            JournalEntry.tenant_id == tenant.id,
            JournalEntry.reference_type == "insurance_claim_write_off",
            JournalEntry.reference_id == claim.id))
        lines = (await db.scalars(select(JournalLine).where(
            JournalLine.journal_entry_id == write_off_entry.id))).all()
        expense = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "5900"))
        debit_line = next(line for line in lines if line.debit > 0)
        credit_line = next(line for line in lines if line.credit > 0)
        assert debit_line.account_id == expense.id and debit_line.debit == Decimal("50.00")
        assert credit_line.account_id == receivable.id and credit_line.credit == Decimal("50.00")
        with pytest.raises(ValueError, match="exceeds the uncollected claim balance"):
            await write_off_claim(db, tenant.id, claim.id, {
                "amount": "1.00", "reason": "Again"}, "test-device")
    await engine.dispose()
