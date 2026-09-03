"""Server-side financial authorization for protected clinical services.

This module is intentionally independent from route/UI state.  A caller must
ask it before returning laboratory or pharmacy clinical content, and again
before performing the action.  Payment, HMO clearance and emergency care are
different sources for the same authorization decision.
"""

import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.clinical import PharmacyInvoice
from app.models.hospital import (
    ClinicalInvoice,
    EmergencyCareOverride,
    HmoServiceCoverage,
    ServiceAuthorization,
)
from app.services.audit import audit

RELEASED_STATUSES = {"authorized", "emergency_authorized"}


class ServiceLockedError(ValueError):
    """Raised when a protected service is not financially authorized."""


async def ensure_pending_service_authorization(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    patient_id: uuid.UUID,
    encounter_id: uuid.UUID | None,
    service_type: str,
    service_id: uuid.UUID,
    clinical_invoice_id: uuid.UUID | None = None,
    pharmacy_invoice_id: uuid.UUID | None = None,
    device_id: str,
) -> ServiceAuthorization:
    """Create the one authorization record for a service, safely on retries."""
    record = await db.scalar(select(ServiceAuthorization).where(
        ServiceAuthorization.tenant_id == tenant_id,
        ServiceAuthorization.service_type == service_type,
        ServiceAuthorization.service_id == service_id,
    ).with_for_update())
    if record:
        if clinical_invoice_id and not record.clinical_invoice_id:
            record.clinical_invoice_id = clinical_invoice_id
        if pharmacy_invoice_id and not record.pharmacy_invoice_id:
            record.pharmacy_invoice_id = pharmacy_invoice_id
        return record
    record = ServiceAuthorization(
        tenant_id=tenant_id,
        patient_id=patient_id,
        encounter_id=encounter_id,
        service_type=service_type,
        service_id=service_id,
        clinical_invoice_id=clinical_invoice_id,
        pharmacy_invoice_id=pharmacy_invoice_id,
    )
    db.add(record)
    await db.flush()
    await audit(db, tenant_id, "service_authorization.pending", "service_authorization",
                str(record.id), {
                    "service_type": service_type,
                    "service_id": str(service_id),
                    "clinical_invoice_id": str(clinical_invoice_id) if clinical_invoice_id else None,
                    "pharmacy_invoice_id": str(pharmacy_invoice_id) if pharmacy_invoice_id else None,
                }, device_id)
    return record


async def authorization_for_service(db: AsyncSession, tenant_id: uuid.UUID,
                                    service_type: str, service_id: uuid.UUID) -> ServiceAuthorization | None:
    return await db.scalar(select(ServiceAuthorization).where(
        ServiceAuthorization.tenant_id == tenant_id,
        ServiceAuthorization.service_type == service_type,
        ServiceAuthorization.service_id == service_id,
    ))


async def assert_service_released(db: AsyncSession, tenant_id: uuid.UUID,
                                  service_type: str, service_id: uuid.UUID) -> ServiceAuthorization:
    record = await authorization_for_service(db, tenant_id, service_type, service_id)
    if not record or record.status not in RELEASED_STATUSES:
        raise ServiceLockedError("service is awaiting verified payment, cover, or emergency authorization")
    return record


async def authorize_invoice(db: AsyncSession, tenant_id: uuid.UUID, *, invoice_kind: str,
                            invoice_id: uuid.UUID, source: str, device_id: str) -> list[ServiceAuthorization]:
    """Release every service tied to a fully-settled invoice exactly once."""
    column = (ServiceAuthorization.clinical_invoice_id if invoice_kind == "clinical"
              else ServiceAuthorization.pharmacy_invoice_id)
    records = (await db.scalars(select(ServiceAuthorization).where(
        ServiceAuthorization.tenant_id == tenant_id,
        column == invoice_id,
    ).with_for_update())).all()
    now = datetime.now(timezone.utc)
    for record in records:
        if record.status in RELEASED_STATUSES:
            continue
        record.status = "authorized"
        record.authorization_source = source
        record.authorized_at = now
        record.revoked_at = None
        await audit(db, tenant_id, "service_authorization.authorized", "service_authorization",
                    str(record.id), {"source": source, "invoice_kind": invoice_kind,
                                     "invoice_id": str(invoice_id)}, device_id)
    return records


async def _invoice_for_authorization(db: AsyncSession, authorization: ServiceAuthorization):
    if authorization.clinical_invoice_id:
        return await db.get(ClinicalInvoice, authorization.clinical_invoice_id)
    if authorization.pharmacy_invoice_id:
        return await db.get(PharmacyInvoice, authorization.pharmacy_invoice_id)
    return None


async def _release_if_verified_hmo_coverage(db: AsyncSession, authorization: ServiceAuthorization,
                                            coverage: HmoServiceCoverage, *, device_id: str) -> bool:
    """Release only when service-level HMO checks and the patient's co-pay clear."""
    invoice = await _invoice_for_authorization(db, authorization)
    now = datetime.now(timezone.utc)
    verification_valid = (
        coverage.enrollee_verified and coverage.service_covered and
        (not coverage.pre_auth_required or bool(coverage.pre_auth_code)) and
        (coverage.expires_at is None or coverage.expires_at > now)
    )
    if not invoice or not verification_valid:
        return False
    if coverage.patient_copay_amount + coverage.hmo_covered_amount != invoice.amount:
        return False
    if invoice.paid_amount < coverage.patient_copay_amount:
        return False
    if authorization.status in RELEASED_STATUSES:
        return True
    authorization.status = "authorized"
    authorization.authorization_source = "verified_hmo_coverage"
    authorization.authorized_at = now
    authorization.revoked_at = None
    await audit(db, authorization.tenant_id, "service_authorization.hmo_authorized",
                "service_authorization", str(authorization.id), {
                    "coverage_id": str(coverage.id), "provider": coverage.provider_name,
                    "copay": str(coverage.patient_copay_amount),
                }, device_id)
    return True


async def verify_hmo_service_coverage(db: AsyncSession, tenant_id: uuid.UUID, *,
                                      service_authorization_id: uuid.UUID,
                                      actor_id: uuid.UUID, payload: dict,
                                      device_id: str) -> HmoServiceCoverage:
    authorization = await db.scalar(select(ServiceAuthorization).where(
        ServiceAuthorization.id == service_authorization_id,
        ServiceAuthorization.tenant_id == tenant_id,
    ).with_for_update())
    if not authorization:
        raise ValueError("service authorization not found")
    invoice = await _invoice_for_authorization(db, authorization)
    if not invoice:
        raise ValueError("service authorization has no billable invoice")
    copay = Decimal(str(payload["patient_copay_amount"]))
    covered = Decimal(str(payload["hmo_covered_amount"]))
    if copay + covered != invoice.amount:
        raise ValueError("patient co-pay plus HMO cover must equal the service invoice amount")
    if payload.get("pre_auth_required") and not payload.get("pre_auth_code"):
        raise ValueError("a pre-authorization code is required for this service")
    existing = await db.scalar(select(HmoServiceCoverage).where(
        HmoServiceCoverage.service_authorization_id == authorization.id,
    ).with_for_update())
    now = datetime.now(timezone.utc)
    values = {
        "provider_name": payload["provider_name"].strip(),
        "hmo_member_id": payload["hmo_member_id"].strip(),
        "enrollee_verified": payload["enrollee_verified"],
        "service_covered": payload["service_covered"],
        "pre_auth_required": payload["pre_auth_required"],
        "pre_auth_code": payload.get("pre_auth_code"),
        "patient_copay_amount": copay,
        "hmo_covered_amount": covered,
        "verification_method": payload["verification_method"],
        "verified_by": actor_id,
        "verified_at": now,
        "expires_at": payload.get("expires_at"),
        "notes": payload.get("notes"),
    }
    if existing:
        for key, value in values.items():
            setattr(existing, key, value)
        coverage = existing
    else:
        coverage = HmoServiceCoverage(
            tenant_id=tenant_id, service_authorization_id=authorization.id, **values,
        )
        db.add(coverage)
        await db.flush()
    await audit(db, tenant_id, "service_authorization.hmo_verified",
                "service_authorization", str(authorization.id), {
                    "coverage_id": str(coverage.id), "provider": coverage.provider_name,
                    "enrollee_verified": coverage.enrollee_verified,
                    "service_covered": coverage.service_covered,
                    "pre_auth_required": coverage.pre_auth_required,
                    "copay": str(copay),
                }, device_id)
    await _release_if_verified_hmo_coverage(db, authorization, coverage, device_id=device_id)
    return coverage


async def release_hmo_coverages_after_invoice_payment(db: AsyncSession, tenant_id: uuid.UUID, *,
                                                      invoice_kind: str, invoice_id: uuid.UUID,
                                                      device_id: str) -> list[ServiceAuthorization]:
    column = (ServiceAuthorization.clinical_invoice_id if invoice_kind == "clinical"
              else ServiceAuthorization.pharmacy_invoice_id)
    authorizations = (await db.scalars(select(ServiceAuthorization).where(
        ServiceAuthorization.tenant_id == tenant_id, column == invoice_id,
    ).with_for_update())).all()
    released: list[ServiceAuthorization] = []
    for authorization in authorizations:
        coverage = await db.scalar(select(HmoServiceCoverage).where(
            HmoServiceCoverage.service_authorization_id == authorization.id,
        ))
        if coverage and await _release_if_verified_hmo_coverage(db, authorization, coverage,
                                                                 device_id=device_id):
            released.append(authorization)
    return released


async def grant_emergency_override(db: AsyncSession, tenant_id: uuid.UUID, *,
                                   service_type: str, service_id: uuid.UUID,
                                   actor_id: uuid.UUID, reason: str,
                                   device_id: str) -> ServiceAuthorization:
    if not reason or len(reason.strip()) < 5:
        raise ValueError("an emergency override reason is required")
    record = await db.scalar(select(ServiceAuthorization).where(
        ServiceAuthorization.tenant_id == tenant_id,
        ServiceAuthorization.service_type == service_type,
        ServiceAuthorization.service_id == service_id,
    ).with_for_update())
    if not record:
        raise ValueError("service authorization not found")
    existing = await db.scalar(select(EmergencyCareOverride).where(
        EmergencyCareOverride.service_authorization_id == record.id).with_for_update())
    if existing:
        return record
    record.status = "emergency_authorized"
    record.authorization_source = "emergency_override"
    record.authorized_at = datetime.now(timezone.utc)
    record.reason = reason.strip()
    override = EmergencyCareOverride(
        tenant_id=tenant_id,
        service_authorization_id=record.id,
        invoked_by=actor_id,
        reason=reason.strip(),
    )
    db.add(override)
    await db.flush()
    await audit(db, tenant_id, "service_authorization.emergency_override", "service_authorization",
                str(record.id), {"service_type": service_type, "service_id": str(service_id),
                                 "override_id": str(override.id)}, device_id, reason=reason.strip())
    return record


async def reconcile_emergency_override(db: AsyncSession, tenant_id: uuid.UUID, *,
                                       authorization_id: uuid.UUID, actor_id: uuid.UUID,
                                       billing_status: str, note: str,
                                       device_id: str) -> EmergencyCareOverride:
    override = await db.scalar(select(EmergencyCareOverride).where(
        EmergencyCareOverride.tenant_id == tenant_id,
        EmergencyCareOverride.service_authorization_id == authorization_id,
    ).with_for_update())
    if not override:
        raise ValueError("emergency override not found")
    if override.billing_status != "reconciliation_due":
        return override
    override.billing_status = billing_status
    override.reconciled_by = actor_id
    override.reconciled_at = datetime.now(timezone.utc)
    override.reconciliation_note = note.strip()
    await audit(db, tenant_id, "service_authorization.emergency_reconciled", "service_authorization",
                str(authorization_id), {"billing_status": billing_status}, device_id,
                reason=note.strip())
    return override
