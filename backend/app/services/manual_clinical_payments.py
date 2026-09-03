"""Provider-neutral bank-transfer submission and independent verification."""

import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.hospital import ClinicalInvoice, ClinicalPaymentAttempt, ServiceAuthorization
from app.services.audit import audit
from app.services.hospital import pay_clinical_invoice


async def submit_transfer(db: AsyncSession, *, tenant_id: uuid.UUID, patient_id: uuid.UUID,
                          invoice_id: uuid.UUID, amount: Decimal, bank_reference: str,
                          provider: str, submitted_by: uuid.UUID, proof_url: str | None,
                          device_id: str) -> ClinicalPaymentAttempt:
    invoice = await db.scalar(select(ClinicalInvoice).where(
        ClinicalInvoice.id == invoice_id, ClinicalInvoice.tenant_id == tenant_id,
        ClinicalInvoice.patient_id == patient_id,
    ).with_for_update())
    if not invoice or invoice.status == "paid":
        raise ValueError("invoice is not available for payment submission")
    if amount > invoice.amount - invoice.paid_amount:
        raise ValueError("submitted amount exceeds the outstanding invoice balance")
    authorization = await db.scalar(select(ServiceAuthorization).where(
        ServiceAuthorization.tenant_id == tenant_id,
        ServiceAuthorization.clinical_invoice_id == invoice.id,
    ).with_for_update())
    if not authorization:
        raise ValueError("invoice is not a protected clinical service")
    reference = bank_reference.strip()
    # Provider references are globally unique in the database. A raw bank
    # reference is not: two different banks/tenants may legitimately issue
    # the same text reference. Store an opaque tenant-scoped idempotency key
    # and retain the raw reference only for the verifier.
    provider_reference = f"manual:{uuid.uuid5(uuid.NAMESPACE_URL, f'{tenant_id}:{provider}:{reference}')}"
    existing = await db.scalar(select(ClinicalPaymentAttempt).where(
        ClinicalPaymentAttempt.provider_reference == provider_reference,
    ).with_for_update())
    if existing:
        if (existing.tenant_id == tenant_id and
                existing.service_authorization_id == authorization.id and
                existing.amount == amount):
            return existing
        raise ValueError("bank reference has already been used")
    attempt = ClinicalPaymentAttempt(
        tenant_id=tenant_id, service_authorization_id=authorization.id,
        provider=provider[:30], provider_reference=provider_reference,
        submitted_reference=reference, amount=amount, status="submitted",
        submitted_by=submitted_by, proof_url=proof_url,
    )
    db.add(attempt)
    await db.flush()
    await audit(db, tenant_id, "clinical_payment.submitted", "clinical_payment_attempt",
                str(attempt.id), {"invoice_id": str(invoice.id), "amount": str(amount),
                                  "provider": attempt.provider, "reference": reference}, device_id)
    return attempt


async def verify_transfer(db: AsyncSession, *, tenant_id: uuid.UUID, attempt_id: uuid.UUID,
                          accepted: bool, verifier_id: uuid.UUID, note: str,
                          device_id: str) -> ClinicalPaymentAttempt:
    attempt = await db.scalar(select(ClinicalPaymentAttempt).where(
        ClinicalPaymentAttempt.id == attempt_id, ClinicalPaymentAttempt.tenant_id == tenant_id,
    ).with_for_update())
    if not attempt:
        raise ValueError("payment submission not found")
    if attempt.status != "submitted":
        return attempt
    if attempt.submitted_by == verifier_id:
        raise ValueError("a different billing staff member must verify this payment")
    now = datetime.now(timezone.utc)
    attempt.verified_by = verifier_id
    attempt.verified_at = now
    attempt.verification_note = note.strip()
    if not accepted:
        attempt.status = "rejected"
        await audit(db, tenant_id, "clinical_payment.rejected", "clinical_payment_attempt",
                    str(attempt.id), {"reference": attempt.submitted_reference}, device_id,
                    reason=attempt.verification_note)
        return attempt
    authorization = await db.scalar(select(ServiceAuthorization).where(
        ServiceAuthorization.id == attempt.service_authorization_id,
        ServiceAuthorization.tenant_id == tenant_id,
    ))
    invoice_id = authorization.clinical_invoice_id if authorization else None
    if not invoice_id:
        raise ValueError("payment submission is not linked to a clinical invoice")
    await pay_clinical_invoice(
        db, tenant_id, invoice_id, attempt.amount, device_id,
        receipt_account_code="1020", receipt_account_name="Bank transfer clearing",
    )
    attempt.status = "verified"
    attempt.paid_at = now
    await audit(db, tenant_id, "clinical_payment.verified", "clinical_payment_attempt",
                str(attempt.id), {"invoice_id": str(invoice_id), "amount": str(attempt.amount),
                                  "reference": attempt.submitted_reference}, device_id,
                reason=attempt.verification_note)
    return attempt
