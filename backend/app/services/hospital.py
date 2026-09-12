import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounting import JournalEntry, JournalLine, Receivable
from app.models.clinical import Encounter, Patient
from app.models.hospital import (
    Appointment,
    ConsultationFeePolicy,
    ConsultationNote,
    Admission,
    Bed,
    ClinicalInvoice,
    DiagnosticTest,
    LabOrder,
    LabOrderItem,
    NursingNote,
    PatientAllergy,
    PatientCommunication,
    PatientWallet,
    PatientWalletTransaction,
    ProviderSchedule,
    RadiologyOrder,
    Referral,
    ServiceAuthorization,
    VitalSign,
    Ward,
)
from app.models.organization import Branch, Employee, TenantSettings
from app.schemas.hospital import HmoTenantSettings
from app.services.accounting import account
from app.services.audit import audit
from app.services.service_authorization import (
    assert_service_released,
    authorize_invoice,
    ensure_pending_service_authorization,
    release_hmo_coverages_after_invoice_payment,
)

CLINICIAN_UNAVAILABLE_MESSAGE = (
    "Sorry, this clinician is not available for the selected date and time. "
    "Please check another clinician."
)


async def _patient(db, tenant_id, patient_id):
    patient = await db.scalar(select(Patient).where(
        Patient.id == uuid.UUID(str(patient_id)), Patient.tenant_id == tenant_id,
        Patient.active.is_(True)))
    if not patient:
        raise ValueError("patient not found")
    return patient


async def clinical_invoice_branch_ids(db: AsyncSession, tenant_id: uuid.UUID,
                                      encounter_id: uuid.UUID | None,
                                      admission_id: uuid.UUID | None) -> list[str]:
    """Return the one hospital branch to which an invoice is tied."""
    branches: set[str] = set()
    if encounter_id:
        encounter = await db.get(Encounter, encounter_id)
        if not encounter or encounter.tenant_id != tenant_id or not encounter.branch_id:
            raise ValueError("invoice is not linked to a branch-scoped encounter")
        branches.add(str(encounter.branch_id))
    if admission_id:
        admission = await db.get(Admission, admission_id)
        bed = await db.get(Bed, admission.bed_id) if admission else None
        ward = await db.get(Ward, bed.ward_id) if bed else None
        if not ward or ward.tenant_id != tenant_id:
            raise ValueError("invoice is not linked to a branch-scoped admission")
        branches.add(str(ward.branch_id))
    if len(branches) != 1:
        raise ValueError("invoice must be linked to exactly one hospital branch")
    return list(branches)


async def update_hmo_tenant_settings(db: AsyncSession, tenant_id: uuid.UUID,
                                     payload: dict[str, Any], device_id: str) -> HmoTenantSettings:
    """Persist one tenant's offline-safe HMO policy.

    This is shared by the local API and the cloud edge-command handler so an
    on-site administrator's policy change is validated identically before it
    is replicated.  Provider credentials are deliberately not part of this
    policy snapshot; live HMO integrations remain cloud-owned.
    """
    data = HmoTenantSettings.model_validate(payload)
    names = [provider.name.strip().casefold() for provider in data.providers]
    if len(names) != len(set(names)):
        raise ValueError("each HMO provider can be configured only once")
    if data.enabled and not any(provider.active for provider in data.providers):
        raise ValueError("add at least one active HMO provider before enabling HMO cover")
    if data.enabled and not data.verification_methods:
        raise ValueError("select at least one HMO verification method")
    settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == tenant_id))
    if not settings:
        settings = TenantSettings(tenant_id=tenant_id)
        db.add(settings)
    flags = dict(settings.feature_flags or {})
    flags["hmo"] = data.model_dump(mode="json")
    settings.feature_flags = flags
    await audit(db, tenant_id, "hmo.settings_updated", "tenant_settings", str(settings.id),
                {"hmo": flags["hmo"]}, device_id)
    return data


async def active_consultation_fee(db: AsyncSession, tenant_id: uuid.UUID) -> ConsultationFeePolicy:
    policy = await db.scalar(select(ConsultationFeePolicy).where(
        ConsultationFeePolicy.tenant_id == tenant_id,
        ConsultationFeePolicy.active.is_(True),
    ).order_by(ConsultationFeePolicy.effective_from.desc()))
    if not policy:
        raise ValueError("the tenant has not configured an active consultation fee")
    return policy


async def set_consultation_fee(db: AsyncSession, tenant_id: uuid.UUID, *, amount: Decimal,
                               currency: str, configured_by: uuid.UUID,
                               device_id: str) -> ConsultationFeePolicy:
    now = datetime.now(timezone.utc)
    active = (await db.scalars(select(ConsultationFeePolicy).where(
        ConsultationFeePolicy.tenant_id == tenant_id,
        ConsultationFeePolicy.active.is_(True),
    ).with_for_update())).all()
    for policy in active:
        policy.active = False
        policy.retired_at = now
    policy = ConsultationFeePolicy(
        tenant_id=tenant_id, amount=amount, currency=currency.upper(), active=True,
        effective_from=now, configured_by=configured_by,
    )
    db.add(policy)
    await db.flush()
    await audit(db, tenant_id, "consultation_fee.configured", "consultation_fee_policy",
                str(policy.id), {"amount": str(amount), "currency": policy.currency}, device_id)
    return policy


def _is_clinician(employee: Employee) -> bool:
    return bool(
        (employee.job_title and any(word in employee.job_title.lower()
                                    for word in ("doctor", "physician", "clinician", "nurse")))
        or employee.role.lower() in {"doctor", "clinician", "nurse", "medical_officer"}
    )


async def clinician_availability(db: AsyncSession, tenant_id: uuid.UUID, *,
                                 branch_id: uuid.UUID, clinician_id: uuid.UUID,
                                 scheduled_for: datetime, duration_minutes: int,
                                 lock: bool = False,
                                 exclude_appointment_id: uuid.UUID | None = None) -> dict[str, str | bool]:
    """Return booking-safe availability without reserving a consultation slot."""
    clinician_query = select(Employee).where(
        Employee.tenant_id == tenant_id, Employee.user_id == clinician_id,
        Employee.active.is_(True), Employee.employment_status == "active",
    )
    if lock:
        clinician_query = clinician_query.with_for_update()
    clinician = await db.scalar(clinician_query)
    if not clinician or not _is_clinician(clinician):
        return {"available": False, "reason": "inactive_or_invalid_clinician",
                "message": CLINICIAN_UNAVAILABLE_MESSAGE}
    if clinician.branch_id and clinician.branch_id != branch_id:
        return {"available": False, "reason": "branch_mismatch",
                "message": CLINICIAN_UNAVAILABLE_MESSAGE}
    appointment_end = scheduled_for + timedelta(minutes=duration_minutes)
    schedules = (await db.scalars(select(ProviderSchedule).where(
        ProviderSchedule.tenant_id == tenant_id, ProviderSchedule.clinician_id == clinician_id,
        ProviderSchedule.active.is_(True)))).all()
    if schedules:
        appointment_date = scheduled_for.date()
        appointment_time = scheduled_for.timetz().replace(tzinfo=None)
        if any(item.schedule_type == "leave" and
               (item.effective_from is None or appointment_date >= item.effective_from) and
               (item.effective_to is None or appointment_date <= item.effective_to)
               for item in schedules):
            return {"available": False, "reason": "leave",
                    "message": CLINICIAN_UNAVAILABLE_MESSAGE}
        working = [item for item in schedules if item.schedule_type == "working" and
                   (item.branch_id is None or item.branch_id == branch_id) and
                   item.weekday == appointment_date.weekday() and item.start_time and item.end_time and
                   (item.effective_from is None or appointment_date >= item.effective_from) and
                   (item.effective_to is None or appointment_date <= item.effective_to) and
                   appointment_end.date() == appointment_date and
                   item.start_time <= appointment_time and appointment_time < item.end_time and
                   appointment_end.timetz().replace(tzinfo=None) <= item.end_time]
        if not working:
            return {"available": False, "reason": "outside_working_hours",
                    "message": CLINICIAN_UNAVAILABLE_MESSAGE}
    appointments_query = select(Appointment).where(
        Appointment.tenant_id == tenant_id,
        Appointment.clinician_id == clinician_id,
        Appointment.status.in_(["assigned", "checked_in"]),
    )
    if lock:
        appointments_query = appointments_query.with_for_update()
    existing = (await db.scalars(appointments_query)).all()
    for prior in existing:
        if exclude_appointment_id and prior.id == exclude_appointment_id:
            continue
        prior_end = prior.scheduled_for + timedelta(minutes=prior.duration_minutes)
        if scheduled_for < prior_end and prior.scheduled_for < appointment_end:
            return {"available": False, "reason": "overlapping_appointment",
                    "message": CLINICIAN_UNAVAILABLE_MESSAGE}
    return {"available": True, "reason": "available", "message": "Clinician is available for this appointment."}


async def _assert_clinician_available(db: AsyncSession, tenant_id: uuid.UUID, *,
                                      branch_id: uuid.UUID, clinician_id: uuid.UUID,
                                      scheduled_for: datetime, duration_minutes: int,
                                      exclude_appointment_id: uuid.UUID | None = None) -> None:
    """Recheck availability while assignment holds the appointment transaction lock."""
    availability = await clinician_availability(
        db, tenant_id, branch_id=branch_id, clinician_id=clinician_id,
        scheduled_for=scheduled_for, duration_minutes=duration_minutes, lock=True,
        exclude_appointment_id=exclude_appointment_id,
    )
    if not availability["available"]:
        raise ValueError(str(availability["message"]))


async def create_appointment(db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID,
                             payload: dict[str, Any], device_id: str):
    """Book an outpatient visit.  Check-in later creates the actual encounter."""
    patient = await _patient(db, tenant_id, payload["patient_id"])
    branch = await db.scalar(select(Branch).where(
        Branch.id == uuid.UUID(str(payload["branch_id"])), Branch.tenant_id == tenant_id,
        Branch.active.is_(True)))
    if not branch:
        raise ValueError("active branch not found")
    preferred_clinician_id = (uuid.UUID(str(payload.get("preferred_clinician_id") or payload["clinician_id"]))
                              if payload.get("preferred_clinician_id") or payload.get("clinician_id") else None)
    scheduled_for = payload["scheduled_for"]
    if isinstance(scheduled_for, str):
        scheduled_for = datetime.fromisoformat(scheduled_for.replace("Z", "+00:00"))
    if scheduled_for.tzinfo is None:
        scheduled_for = scheduled_for.replace(tzinfo=timezone.utc)
    if preferred_clinician_id:
        await _assert_clinician_available(
            db, tenant_id, branch_id=branch.id, clinician_id=preferred_clinician_id,
            scheduled_for=scheduled_for, duration_minutes=payload.get("duration_minutes", 30),
        )
    fee = await active_consultation_fee(db, tenant_id)
    appointment = Appointment(
        tenant_id=tenant_id, patient_id=patient.id, branch_id=branch.id,
        preferred_clinician_id=preferred_clinician_id, booked_by_user_id=user_id,
        scheduled_for=scheduled_for, duration_minutes=payload.get("duration_minutes", 30),
        reason=payload.get("reason"), status="pending_payment",
    )
    db.add(appointment)
    await db.flush()
    invoice = ClinicalInvoice(
        tenant_id=tenant_id, patient_id=patient.id, description="Consultation fee",
        amount=fee.amount, status="unpaid",
    )
    db.add(invoice)
    await db.flush()
    appointment.consultation_invoice_id = invoice.id
    # Consultation revenue enters the ledger at booking, exactly like every
    # other clinical invoice: Dr patient receivables / Cr service revenue.
    # Cancellation then reverses the posting through the standard void path.
    revenue = await account(db, tenant_id, "4100", "Clinical service revenue", "income")
    receivable = await account(db, tenant_id, "1100", "Patient receivables", "asset")
    journal = JournalEntry(tenant_id=tenant_id, reference_type="clinical_invoice",
                           reference_id=invoice.id, description=invoice.description)
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=receivable.id,
                       debit=invoice.amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=revenue.id,
                       debit=0, credit=invoice.amount))
    db.add(Receivable(tenant_id=tenant_id, reference=f"CL-{invoice.id}",
                      description=invoice.description, amount=invoice.amount,
                      source_type="clinical_invoice", source_id=invoice.id,
                      source_journal_entry_id=journal.id))
    await ensure_pending_service_authorization(
        db, tenant_id=tenant_id, patient_id=patient.id, encounter_id=None,
        service_type="appointment", service_id=appointment.id,
        clinical_invoice_id=invoice.id, device_id=device_id,
    )
    await audit(db, tenant_id, "appointment.booked", "appointment", str(appointment.id), {
        "patient_id": str(patient.id), "branch_id": str(branch.id),
        "scheduled_for": scheduled_for.isoformat(), "consultation_invoice_id": str(invoice.id),
        "consultation_fee": str(fee.amount),
    }, device_id)
    return appointment


async def assign_appointment_clinician(db: AsyncSession, tenant_id: uuid.UUID, *,
                                       appointment_id: uuid.UUID, clinician_id: uuid.UUID,
                                       device_id: str) -> Appointment:
    appointment = await db.scalar(select(Appointment).where(
        Appointment.id == appointment_id, Appointment.tenant_id == tenant_id,
    ).with_for_update())
    if not appointment:
        raise ValueError("appointment not found")
    if appointment.status in {"cancelled", "no_show", "completed", "checked_in"}:
        raise ValueError("appointment cannot be assigned in its current state")
    await assert_service_released(db, tenant_id, "appointment", appointment.id)
    await _assert_clinician_available(
        db, tenant_id, branch_id=appointment.branch_id, clinician_id=clinician_id,
        scheduled_for=appointment.scheduled_for, duration_minutes=appointment.duration_minutes,
    )
    appointment.clinician_id = clinician_id
    appointment.status = "assigned"
    await audit(db, tenant_id, "appointment.assigned", "appointment", str(appointment.id), {
        "clinician_id": str(clinician_id), "branch_id": str(appointment.branch_id),
    }, device_id)
    return appointment


async def _encounter_for_patient(db, tenant_id, patient_id, encounter_id):
    if not encounter_id:
        return None
    encounter = await db.scalar(select(Encounter).where(
        Encounter.id == uuid.UUID(str(encounter_id)), Encounter.tenant_id == tenant_id,
        Encounter.patient_id == uuid.UUID(str(patient_id))))
    if not encounter:
        raise ValueError("encounter not found for patient")
    return encounter


async def record_vitals(db, tenant_id, user_id, payload, device_id):
    patient = await _patient(db, tenant_id, payload["patient_id"])
    encounter = await _encounter_for_patient(db, tenant_id, patient.id, payload.get("encounter_id"))
    record = VitalSign(tenant_id=tenant_id, patient_id=patient.id,
                       encounter_id=encounter.id if encounter else None,
                       recorded_by=user_id, recorded_at=datetime.now(timezone.utc),
                       **{key: payload.get(key) for key in ("temperature_c", "pulse_bpm", "respiratory_rate", "systolic_bp", "diastolic_bp", "oxygen_saturation", "weight_kg", "notes")})
    db.add(record); await db.flush()
    await audit(db, tenant_id, "vitals.recorded", "vital_sign", str(record.id), {"patient_id": str(patient.id)}, device_id)
    return record


async def add_allergy(db, tenant_id, user_id, payload, device_id):
    patient = await _patient(db, tenant_id, payload["patient_id"])
    record = PatientAllergy(tenant_id=tenant_id, patient_id=patient.id, recorded_by=user_id, **{key: payload[key] for key in ("allergen", "reaction", "severity")})
    db.add(record); await db.flush()
    await audit(db, tenant_id, "allergy.recorded", "patient_allergy", str(record.id), {"patient_id": str(patient.id), "allergen": record.allergen}, device_id)
    return record


async def add_consultation_note(db, tenant_id, user_id, payload, device_id):
    patient = await _patient(db, tenant_id, payload["patient_id"])
    encounter = await _encounter_for_patient(db, tenant_id, patient.id, payload["encounter_id"])
    if not encounter:
        raise ValueError("encounter is required")
    record = ConsultationNote(tenant_id=tenant_id, patient_id=patient.id, encounter_id=encounter.id,
                              clinician_id=user_id, **{key: payload.get(key) for key in ("subjective", "objective", "assessment", "plan")})
    db.add(record); await db.flush()
    await audit(db, tenant_id, "consultation.note.created", "consultation_note", str(record.id), {"patient_id": str(patient.id), "encounter_id": str(encounter.id)}, device_id)
    return record


async def create_referral(db, tenant_id, user_id, payload, device_id):
    patient = await _patient(db, tenant_id, payload["patient_id"])
    encounter = await _encounter_for_patient(db, tenant_id, patient.id, payload.get("encounter_id"))
    record = Referral(tenant_id=tenant_id, patient_id=patient.id,
                      encounter_id=encounter.id if encounter else None,
                      referred_by=user_id, referred_to=payload["referred_to"],
                      reason=payload["reason"], urgency=payload.get("urgency", "routine"), notes=payload.get("notes"))
    db.add(record); await db.flush()
    await audit(db, tenant_id, "referral.created", "referral", str(record.id), {"patient_id": str(patient.id), "referred_to": record.referred_to}, device_id)
    return record


async def update_appointment_status(db: AsyncSession, tenant_id: uuid.UUID,
                                    appointment_id: uuid.UUID, status: str,
                                    cancellation_reason: str | None, device_id: str):
    appointment = await db.scalar(select(Appointment).where(
        Appointment.id == appointment_id, Appointment.tenant_id == tenant_id))
    if not appointment:
        raise ValueError("appointment not found")
    transitions = {
        "pending_payment": {"cancelled", "no_show"},
        "booked": {"confirmed", "cancelled", "no_show"},
        "confirmed": {"cancelled", "no_show"},
        "assigned": {"cancelled", "no_show"},
        "checked_in": {"completed"},
    }
    if appointment.status == status:
        return appointment
    if status not in transitions.get(appointment.status, set()):
        raise ValueError(f"cannot change a {appointment.status} appointment to {status}")
    if status == "cancelled" and not cancellation_reason:
        raise ValueError("a cancellation reason is required")
    appointment.status = status
    appointment.cancellation_reason = cancellation_reason if status == "cancelled" else None
    await audit(db, tenant_id, f"appointment.{status}", "appointment", str(appointment.id), {
        "reason": appointment.cancellation_reason,
    }, device_id)
    return appointment


async def cancel_appointment_billing(db: AsyncSession, tenant_id: uuid.UUID, *,
                                     appointment: Appointment, reason: str,
                                     actor_id: uuid.UUID, device_id: str) -> bool:
    """Void an unpaid consultation charge; paid cancellations require refund handling."""
    if not appointment.consultation_invoice_id:
        return False
    invoice = await db.scalar(select(ClinicalInvoice).where(
        ClinicalInvoice.id == appointment.consultation_invoice_id,
        ClinicalInvoice.tenant_id == tenant_id,
    ).with_for_update())
    authorization = await db.scalar(select(ServiceAuthorization).where(
        ServiceAuthorization.tenant_id == tenant_id,
        ServiceAuthorization.service_type == "appointment",
        ServiceAuthorization.service_id == appointment.id,
    ).with_for_update())
    now = datetime.now(timezone.utc)
    if authorization:
        authorization.status = "cancelled"
        authorization.reason = reason
        authorization.revoked_at = now
    if not invoice or invoice.paid_amount > 0:
        await audit(db, tenant_id, "appointment.cancellation_requires_refund", "appointment",
                    str(appointment.id), {"consultation_invoice_id": str(appointment.consultation_invoice_id)},
                    device_id, reason=reason)
        return True
    if invoice.status == "voided":
        return False
    invoice.status = "voided"
    receivable = await db.scalar(select(Receivable).where(
        Receivable.tenant_id == tenant_id, Receivable.source_type == "clinical_invoice",
        Receivable.source_id == invoice.id,
    ).with_for_update())
    if receivable:
        receivable.status = "voided"
    original = await db.scalar(select(JournalEntry).where(
        JournalEntry.tenant_id == tenant_id, JournalEntry.reference_type == "clinical_invoice",
        JournalEntry.reference_id == invoice.id,
    ).with_for_update())
    if original and not original.reversed_by_id:
        reversal = JournalEntry(
            tenant_id=tenant_id, reference_type="clinical_invoice_void", reference_id=invoice.id,
            description=f"Void consultation invoice: {invoice.description}",
            posted=True, posted_at=now, approval_status="approved", created_by_user_id=actor_id,
            approved_by=actor_id, reversal_of_id=original.id, reversal_reason=reason,
        )
        db.add(reversal)
        await db.flush()
        lines = (await db.scalars(select(JournalLine).where(
            JournalLine.journal_entry_id == original.id))).all()
        for line in lines:
            db.add(JournalLine(journal_entry_id=reversal.id, account_id=line.account_id,
                               debit=line.credit, credit=line.debit))
        original.reversed_by_id, original.reversal_reason = reversal.id, reason
    await audit(db, tenant_id, "clinical_invoice.voided_for_appointment_cancellation",
                "clinical_invoice", str(invoice.id), {"appointment_id": str(appointment.id)},
                device_id, reason=reason)
    return False


async def clinical_invoice_is_collectible(db: AsyncSession, tenant_id: uuid.UUID,
                                          invoice: ClinicalInvoice) -> bool:
    """Prevent legacy cancelled/no-show appointment invoices from being collected."""
    if invoice.status in {"voided", "cancelled"}:
        return False
    # Older appointment invoices predate service authorizations.  Keep the
    # appointment-to-invoice relation as a second source of truth so those
    # invoices cannot remain payable after a cancellation or no-show.
    appointment = await db.scalar(select(Appointment).where(
        Appointment.tenant_id == tenant_id,
        Appointment.consultation_invoice_id == invoice.id,
    ))
    if appointment and appointment.status in {"cancelled", "no_show"}:
        return False
    authorization = await db.scalar(select(ServiceAuthorization).where(
        ServiceAuthorization.tenant_id == tenant_id,
        ServiceAuthorization.clinical_invoice_id == invoice.id,
    ))
    if not authorization:
        return True
    if authorization.status == "cancelled":
        return False
    if authorization.service_type == "appointment":
        authorized_appointment = await db.get(Appointment, authorization.service_id)
        if authorized_appointment and authorized_appointment.status in {"cancelled", "no_show"}:
            return False
    return True


async def check_in_appointment(db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID,
                               appointment_id: uuid.UUID, device_id: str):
    appointment = await db.scalar(select(Appointment).where(
        Appointment.id == appointment_id, Appointment.tenant_id == tenant_id))
    if not appointment:
        raise ValueError("appointment not found")
    if appointment.status == "checked_in" and appointment.encounter_id:
        encounter = await db.get(Encounter, appointment.encounter_id)
        return appointment, encounter
    if appointment.status not in {"assigned", "booked", "confirmed"}:
        raise ValueError("only an assigned appointment can be checked in")
    await assert_service_released(db, tenant_id, "appointment", appointment.id)
    if not appointment.clinician_id:
        raise ValueError("assign an available clinician before check-in")
    encounter = Encounter(
        tenant_id=tenant_id, patient_id=appointment.patient_id,
        provider_id=appointment.clinician_id, branch_id=appointment.branch_id,
        encounter_type="outpatient", status="open",
        notes=f"Created by appointment check-in: {appointment.id}",
    )
    db.add(encounter)
    await db.flush()
    appointment.encounter_id = encounter.id
    appointment.status = "checked_in"
    appointment.checked_in_at = datetime.now(timezone.utc)
    await audit(db, tenant_id, "appointment.checked_in", "appointment", str(appointment.id), {
        "encounter_id": str(encounter.id), "branch_id": str(appointment.branch_id),
    }, device_id)
    return appointment, encounter


async def create_ward(db: AsyncSession, tenant_id: uuid.UUID, payload: dict[str, Any], device_id: str):
    ward_id = uuid.UUID(str(payload["ward_id"])) if payload.get("ward_id") else None
    if ward_id:
        existing_by_id = await db.scalar(select(Ward).where(
            Ward.id == ward_id, Ward.tenant_id == tenant_id))
        if existing_by_id:
            return existing_by_id
    name = str(payload["name"]).strip()
    existing = await db.scalar(select(Ward).where(
        Ward.tenant_id == tenant_id, Ward.branch_id == uuid.UUID(str(payload["branch_id"])),
        Ward.name.ilike(name), Ward.active.is_(True)))
    if existing:
        raise ValueError(f"a ward named '{name}' already exists at this branch")
    ward = Ward(id=ward_id, tenant_id=tenant_id, branch_id=uuid.UUID(str(payload["branch_id"])),
                name=name, ward_type=str(payload.get("ward_type") or "general"))
    db.add(ward)
    await db.flush()
    await audit(db, tenant_id, "ward.created", "ward", str(ward.id),
                {"name": ward.name, "branch_id": str(ward.branch_id)}, device_id)
    return ward


async def create_bed(db: AsyncSession, tenant_id: uuid.UUID, payload: dict[str, Any], device_id: str):
    bed_id = uuid.UUID(str(payload["bed_id"])) if payload.get("bed_id") else None
    if bed_id:
        existing_by_id = await db.scalar(select(Bed).where(
            Bed.id == bed_id, Bed.tenant_id == tenant_id))
        if existing_by_id:
            return existing_by_id
    ward = await db.scalar(select(Ward).where(Ward.id == uuid.UUID(str(payload["ward_id"])),
                                             Ward.tenant_id == tenant_id, Ward.active.is_(True)))
    if not ward:
        raise ValueError("ward not found")
    bed_number = str(payload["bed_number"]).strip()
    existing = await db.scalar(select(Bed).where(
        Bed.ward_id == ward.id, Bed.bed_number.ilike(bed_number)))
    if existing:
        raise ValueError(f"bed '{bed_number}' already exists in ward {ward.name}")
    bed = Bed(id=bed_id, tenant_id=tenant_id, ward_id=ward.id, bed_number=bed_number)
    db.add(bed)
    await db.flush()
    await audit(db, tenant_id, "bed.created", "bed", str(bed.id),
                {"ward_id": str(ward.id), "bed_number": bed.bed_number}, device_id)
    return bed


async def create_diagnostic_test(db: AsyncSession, tenant_id: uuid.UUID,
                                 payload: dict[str, Any], device_id: str) -> DiagnosticTest:
    test_id = uuid.UUID(str(payload["test_id"])) if payload.get("test_id") else None
    if test_id:
        existing_by_id = await db.scalar(select(DiagnosticTest).where(
            DiagnosticTest.id == test_id, DiagnosticTest.tenant_id == tenant_id))
        if existing_by_id:
            return existing_by_id
    code = str(payload["code"]).strip().upper()
    existing = await db.scalar(select(DiagnosticTest).where(
        DiagnosticTest.tenant_id == tenant_id, DiagnosticTest.code == code))
    if existing:
        raise ValueError("a diagnostic test already uses that code")
    test = DiagnosticTest(
        id=test_id, tenant_id=tenant_id, code=code, name=str(payload["name"]).strip(),
        department="laboratory", specimen_type=payload.get("specimen_type"),
        standard_price=Decimal(str(payload["standard_price"])),
        turnaround_hours=payload.get("turnaround_hours"), result_template=payload.get("result_template"),
    )
    db.add(test)
    await db.flush()
    await audit(db, tenant_id, "diagnostic_test.created", "diagnostic_test", str(test.id), {
        "code": test.code, "name": test.name, "standard_price": str(test.standard_price),
    }, device_id)
    return test


async def admit_patient(db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID,
                        payload: dict[str, Any], device_id: str):
    admission_id = (uuid.UUID(str(payload["admission_id"]))
                    if payload.get("admission_id") else None)
    if admission_id:
        existing = await db.scalar(select(Admission).where(
            Admission.id == admission_id, Admission.tenant_id == tenant_id))
        if existing:
            return existing
    await _patient(db, tenant_id, payload["patient_id"])
    clinician_id = uuid.UUID(str(payload["admitting_clinician_id"]))
    clinician = await db.scalar(select(Employee).where(
        Employee.tenant_id == tenant_id, Employee.user_id == clinician_id,
        Employee.active.is_(True), Employee.employment_status == "active"))
    if not clinician:
        raise ValueError("admitting clinician not found")
    if not ((clinician.job_title and any(word in clinician.job_title.lower() for word in ("doctor", "consultant", "physician", "medical officer")))
            or clinician.role.lower() in {"doctor", "clinician", "medical_officer"}):
        raise ValueError("selected clinician cannot admit patients")
    ward_id = uuid.UUID(str(payload["ward_id"]))
    ward = await db.scalar(select(Ward).where(
        Ward.id == ward_id, Ward.tenant_id == tenant_id, Ward.active.is_(True)))
    if not ward:
        raise ValueError("ward not found")
    bed = await db.scalar(select(Bed).where(
        Bed.id == uuid.UUID(str(payload["bed_id"])), Bed.tenant_id == tenant_id,
        Bed.status == "available"))
    if not bed:
        raise ValueError("bed is not available")
    if bed.ward_id != ward.id:
        raise ValueError("bed does not belong to the selected ward")
    active = await db.scalar(select(Admission).where(
        Admission.patient_id == uuid.UUID(str(payload["patient_id"])),
        Admission.tenant_id == tenant_id, Admission.status == "admitted"))
    if active:
        raise ValueError("patient already has an active admission")
    admitted_at = payload.get("admitted_at")
    if isinstance(admitted_at, str):
        admitted_at = datetime.fromisoformat(admitted_at.replace("Z", "+00:00"))
    if admitted_at and admitted_at.tzinfo is None:
        admitted_at = admitted_at.replace(tzinfo=timezone.utc)
    admission = Admission(id=admission_id, tenant_id=tenant_id,
                          patient_id=uuid.UUID(str(payload["patient_id"])),
                          bed_id=bed.id, ward_id=ward.id, admitted_by=user_id,
                          admitting_clinician_id=clinician_id,
                          admitted_at=admitted_at or datetime.now(timezone.utc),
                          admission_type=payload["admission_type"],
                          provisional_diagnosis=payload["provisional_diagnosis"],
                          reason=payload["reason"], payment_type=payload["payment_type"],
                          referring_doctor=payload.get("referring_doctor") or None,
                          expected_length_of_stay_days=payload.get("expected_length_of_stay_days"),
                          attendant_name=payload.get("attendant_name") or None,
                          attendant_phone=payload.get("attendant_phone") or None,
                          attendant_relationship=payload.get("attendant_relationship") or None)
    bed.status = "occupied"
    db.add(admission)
    await db.flush()
    await audit(db, tenant_id, "admission.created", "admission", str(admission.id),
                {"patient_id": str(admission.patient_id), "bed_id": str(bed.id), "ward_id": str(ward.id),
                 "admitting_clinician_id": str(clinician_id), "admission_type": admission.admission_type,
                 "payment_type": admission.payment_type}, device_id)
    return admission


async def discharge_patient(db: AsyncSession, tenant_id: uuid.UUID, admission_id: uuid.UUID,
                            notes: str | None, device_id: str):
    admission = await db.scalar(select(Admission).where(
        Admission.id == admission_id, Admission.tenant_id == tenant_id,
        Admission.status == "admitted"))
    if not admission:
        existing = await db.scalar(select(Admission).where(
            Admission.id == admission_id, Admission.tenant_id == tenant_id,
            Admission.status == "discharged"))
        if existing:
            return existing
        raise ValueError("active admission not found")
    bed = await db.get(Bed, admission.bed_id)
    if bed:
        bed.status = "available"
    admission.status = "discharged"
    admission.discharged_at = datetime.now(timezone.utc)
    admission.discharge_notes = notes
    await audit(db, tenant_id, "admission.discharged", "admission", str(admission.id),
                {"notes": notes}, device_id)
    return admission


async def add_nursing_note(db: AsyncSession, tenant_id: uuid.UUID, nurse_id: uuid.UUID,
                           payload: dict[str, Any], device_id: str):
    note_id = uuid.UUID(str(payload["nursing_note_id"])) if payload.get("nursing_note_id") else None
    if note_id:
        existing = await db.scalar(select(NursingNote).where(
            NursingNote.id == note_id, NursingNote.tenant_id == tenant_id))
        if existing:
            return existing
    patient = await _patient(db, tenant_id, payload["patient_id"])
    admission_id = uuid.UUID(str(payload["admission_id"])) if payload.get("admission_id") else None
    if admission_id:
        admission = await db.scalar(select(Admission).where(
            Admission.id == admission_id, Admission.tenant_id == tenant_id))
        if not admission:
            raise ValueError("admission not found")
        if admission.patient_id != patient.id:
            raise ValueError("admission does not belong to patient")
    note = NursingNote(id=note_id, tenant_id=tenant_id, patient_id=patient.id,
                       admission_id=admission_id, nurse_id=nurse_id,
                       note_type=payload.get("note_type", "progress"), content=payload["content"])
    db.add(note)
    await db.flush()
    await audit(db, tenant_id, "nursing_note.created", "nursing_note", str(note.id),
                {"patient_id": str(note.patient_id), "note_type": note.note_type}, device_id)
    return note


async def create_lab_order(db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID,
                           payload: dict[str, Any], device_id: str):
    order_id = uuid.UUID(str(payload["lab_order_id"])) if payload.get("lab_order_id") else None
    if order_id:
        existing = await db.scalar(select(LabOrder).where(
            LabOrder.id == order_id, LabOrder.tenant_id == tenant_id))
        if existing:
            return existing
    patient = await _patient(db, tenant_id, payload["patient_id"])
    encounter_id = uuid.UUID(str(payload["encounter_id"])) if payload.get("encounter_id") else None
    if not encounter_id:
        raise ValueError("laboratory orders require a branch-scoped encounter for billing")
    encounter = await db.scalar(select(Encounter).where(
        Encounter.id == encounter_id, Encounter.tenant_id == tenant_id))
    if not encounter:
        raise ValueError("encounter not found")
    if encounter.patient_id != patient.id:
        raise ValueError("encounter does not belong to patient")
    catalog_test = await db.scalar(select(DiagnosticTest).where(
        DiagnosticTest.id == uuid.UUID(str(payload["test_catalog_id"])),
        DiagnosticTest.tenant_id == tenant_id, DiagnosticTest.active.is_(True),
        DiagnosticTest.department == "laboratory"))
    if not catalog_test:
        raise ValueError("active laboratory test not found in the test catalog")
    charge_amount = catalog_test.standard_price
    order = LabOrder(id=order_id, tenant_id=tenant_id, patient_id=patient.id,
                     encounter_id=encounter_id, ordered_by=user_id,
                     test_catalog_id=catalog_test.id, test_name=catalog_test.name,
                     test_code=catalog_test.code, specimen_type=catalog_test.specimen_type,
                     provisional_diagnosis=payload.get("provisional_diagnosis") or None,
                     charge_amount=charge_amount,
                     priority=payload.get("priority", "routine"))
    db.add(order)
    await db.flush()
    invoice = ClinicalInvoice(tenant_id=tenant_id, patient_id=patient.id,
                              encounter_id=encounter_id,
                              description=f"Laboratory test: {order.test_name}", amount=charge_amount)
    db.add(invoice)
    await db.flush()
    order.invoice_id = invoice.id
    db.add(LabOrderItem(
        tenant_id=tenant_id, lab_order_id=order.id, test_catalog_id=catalog_test.id,
        line_number=1, test_name=catalog_test.name, test_code=catalog_test.code,
        specimen_type=catalog_test.specimen_type,
        instructions=payload.get("provisional_diagnosis") or None,
    ))
    await ensure_pending_service_authorization(
        db, tenant_id=tenant_id, patient_id=patient.id, encounter_id=encounter_id,
        service_type="lab_order", service_id=order.id, clinical_invoice_id=invoice.id,
        device_id=device_id,
    )
    receivable = await account(db, tenant_id, "1100", "Patient receivables", "asset")
    revenue = await account(db, tenant_id, "4110", "Laboratory service revenue", "income")
    journal = JournalEntry(tenant_id=tenant_id, reference_type="lab_order", reference_id=order.id,
                           description=invoice.description)
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=receivable.id,
                       debit=charge_amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=revenue.id,
                       debit=0, credit=charge_amount))
    db.add(Receivable(tenant_id=tenant_id, reference=f"LB-{order.id}",
                      description=invoice.description, amount=charge_amount,
                      source_type="clinical_invoice", source_id=invoice.id,
                      source_journal_entry_id=journal.id))
    await audit(db, tenant_id, "lab_order.created", "lab_order", str(order.id), {
        "patient_id": str(order.patient_id), "test_catalog_id": str(catalog_test.id), "test_name": order.test_name,
        "charge_amount": str(charge_amount), "invoice_id": str(invoice.id),
        "journal_entry_id": str(journal.id),
    }, device_id)
    return order


async def result_lab_order(db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID,
                           order_id: uuid.UUID, result: str, device_id: str):
    await assert_service_released(db, tenant_id, "lab_order", order_id)
    order = await db.scalar(select(LabOrder).where(
        LabOrder.id == order_id, LabOrder.tenant_id == tenant_id,
        LabOrder.status == "in_progress"))
    if not order:
        existing = await db.scalar(select(LabOrder).where(
            LabOrder.id == order_id, LabOrder.tenant_id == tenant_id, LabOrder.status == "result_entered"))
        if existing and existing.result == result:
            return existing
        raise ValueError("start laboratory processing before entering a result")
    order.result = result
    order.result_by = user_id
    order.resulted_at = datetime.now(timezone.utc)
    order.status = "result_entered"
    await audit(db, tenant_id, "lab_order.result_entered", "lab_order", str(order.id),
                {"resulted_by": str(user_id)}, device_id)
    return order


async def review_lab_result(db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID,
                            order_id: uuid.UUID, device_id: str):
    order = await db.scalar(select(LabOrder).where(
        LabOrder.id == order_id, LabOrder.tenant_id == tenant_id))
    if not order or order.status not in {"validated", "reviewed"} or not order.result:
        raise ValueError("validated laboratory order not found")
    if order.status == "reviewed":
        return order
    order.reviewed_by = user_id
    order.reviewed_at = datetime.now(timezone.utc)
    order.status = "reviewed"
    db.add(PatientCommunication(
        tenant_id=tenant_id, patient_id=order.patient_id, communication_type="lab_result_ready",
        channel="in_app", recipient=str(order.patient_id), status="sent", sent_at=order.reviewed_at,
        message=f"Your {order.test_name} result has been reviewed and is now available in the patient portal."))
    await audit(db, tenant_id, "lab_order.reviewed", "lab_order", str(order.id), {
        "reviewed_by": str(user_id),
    }, device_id)
    return order


async def update_lab_order_status(db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID,
                                  order_id: uuid.UUID, status: str, device_id: str):
    await assert_service_released(db, tenant_id, "lab_order", order_id)
    allowed = {"ordered": {"sample_collected"}, "sample_collected": {"in_progress"}}
    order = await db.scalar(select(LabOrder).where(LabOrder.id == order_id, LabOrder.tenant_id == tenant_id))
    if not order or status not in allowed.get(order.status, set()):
        raise ValueError("laboratory order cannot move to that status")
    order.status = status
    await audit(db, tenant_id, f"lab_order.{status}", "lab_order", str(order.id), {"performed_by": str(user_id)}, device_id)
    return order


async def validate_lab_result(db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID,
                              order_id: uuid.UUID, device_id: str):
    await assert_service_released(db, tenant_id, "lab_order", order_id)
    order = await db.scalar(select(LabOrder).where(LabOrder.id == order_id, LabOrder.tenant_id == tenant_id,
                                                    LabOrder.status == "result_entered"))
    if not order or not order.result:
        raise ValueError("result-entered laboratory order not found")
    order.status = "validated"
    order.validated_by = user_id
    order.validated_at = datetime.now(timezone.utc)
    await audit(db, tenant_id, "lab_order.validated", "lab_order", str(order.id), {"validated_by": str(user_id)}, device_id)
    return order


async def close_encounter(db: AsyncSession, tenant_id: uuid.UUID, encounter_id: uuid.UUID,
                          notes: str | None, device_id: str):
    encounter = await db.scalar(select(Encounter).where(
        Encounter.id == encounter_id, Encounter.tenant_id == tenant_id,
        Encounter.status == "open"))
    if not encounter:
        raise ValueError("open encounter not found")
    encounter.status = "closed"
    if notes:
        encounter.notes = f"{encounter.notes or ''}\n{notes}".strip()
    await audit(db, tenant_id, "encounter.closed", "encounter", str(encounter.id),
                {"notes": notes}, device_id)
    return encounter


async def create_radiology_order(db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID,
                                 payload: dict[str, Any], device_id: str):
    order_id = (uuid.UUID(str(payload["radiology_order_id"]))
                if payload.get("radiology_order_id") else None)
    if order_id:
        existing = await db.scalar(select(RadiologyOrder).where(
            RadiologyOrder.id == order_id, RadiologyOrder.tenant_id == tenant_id))
        if existing:
            return existing
    patient = await _patient(db, tenant_id, payload["patient_id"])
    encounter_id = uuid.UUID(str(payload["encounter_id"])) if payload.get("encounter_id") else None
    if not encounter_id:
        raise ValueError("radiology orders require a branch-scoped encounter for billing")
    encounter = await db.scalar(select(Encounter).where(
        Encounter.id == encounter_id, Encounter.tenant_id == tenant_id))
    if not encounter:
        raise ValueError("encounter not found")
    if encounter.patient_id != patient.id:
        raise ValueError("encounter does not belong to patient")
    charge_amount = Decimal(str(payload["charge_amount"]))
    if charge_amount <= 0:
        raise ValueError("radiology charge must be positive")
    order = RadiologyOrder(id=order_id, tenant_id=tenant_id, patient_id=patient.id,
                           encounter_id=encounter_id, ordered_by=user_id,
                           study_name=payload["study_name"], charge_amount=charge_amount,
                           priority=payload.get("priority", "routine"), scheduled_for=payload.get("scheduled_for"),
                           modality=payload.get("modality"), room=payload.get("room"), technician_id=payload.get("technician_id"))
    db.add(order)
    await db.flush()
    invoice = ClinicalInvoice(tenant_id=tenant_id, patient_id=patient.id,
                              encounter_id=encounter_id,
                              description=f"Radiology study: {order.study_name}", amount=charge_amount)
    db.add(invoice)
    await db.flush()
    order.invoice_id = invoice.id
    receivable = await account(db, tenant_id, "1100", "Patient receivables", "asset")
    revenue = await account(db, tenant_id, "4120", "Radiology service revenue", "income")
    journal = JournalEntry(tenant_id=tenant_id, reference_type="radiology_order", reference_id=order.id,
                           description=invoice.description)
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=receivable.id,
                       debit=charge_amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=revenue.id,
                       debit=0, credit=charge_amount))
    db.add(Receivable(tenant_id=tenant_id, reference=f"RD-{order.id}",
                      description=invoice.description, amount=charge_amount,
                      source_type="clinical_invoice", source_id=invoice.id,
                      source_journal_entry_id=journal.id))
    await audit(db, tenant_id, "radiology_order.created", "radiology_order", str(order.id), {
        "patient_id": str(order.patient_id), "study_name": order.study_name,
        "charge_amount": str(charge_amount), "invoice_id": str(invoice.id),
        "journal_entry_id": str(journal.id),
    }, device_id)
    return order


async def report_radiology(db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID,
                           order_id: uuid.UUID, report: str, device_id: str):
    order = await db.scalar(select(RadiologyOrder).where(
        RadiologyOrder.id == order_id, RadiologyOrder.tenant_id == tenant_id,
        RadiologyOrder.status == "ordered"))
    if not order:
        existing = await db.scalar(select(RadiologyOrder).where(
            RadiologyOrder.id == order_id, RadiologyOrder.tenant_id == tenant_id,
            RadiologyOrder.status == "reported"))
        if existing and existing.report == report:
            return existing
        raise ValueError("radiology order not found or already reported")
    order.report = report
    order.performed_by = user_id
    order.status = "reported"
    await audit(db, tenant_id, "radiology_order.reported", "radiology_order", str(order.id),
                {"performed_by": str(user_id)}, device_id)
    return order


async def create_clinical_invoice(db: AsyncSession, tenant_id: uuid.UUID,
                                  payload: dict[str, Any], device_id: str):
    invoice_id = (uuid.UUID(str(payload["clinical_invoice_id"]))
                  if payload.get("clinical_invoice_id") else None)
    if invoice_id:
        existing = await db.scalar(select(ClinicalInvoice).where(
            ClinicalInvoice.id == invoice_id, ClinicalInvoice.tenant_id == tenant_id))
        if existing:
            return existing
    patient = await _patient(db, tenant_id, payload["patient_id"])
    encounter_id = uuid.UUID(str(payload["encounter_id"])) if payload.get("encounter_id") else None
    admission_id = uuid.UUID(str(payload["admission_id"])) if payload.get("admission_id") else None
    if encounter_id:
        encounter = await db.scalar(select(Encounter).where(
            Encounter.id == encounter_id, Encounter.tenant_id == tenant_id))
        if not encounter or encounter.patient_id != patient.id:
            raise ValueError("invoice encounter is not available for this patient")
    if admission_id:
        admission = await db.scalar(select(Admission).where(
            Admission.id == admission_id, Admission.tenant_id == tenant_id))
        if not admission or admission.patient_id != patient.id:
            raise ValueError("invoice admission is not available for this patient")
    invoice = ClinicalInvoice(id=invoice_id, tenant_id=tenant_id, patient_id=patient.id,
                              encounter_id=encounter_id, admission_id=admission_id,
                              description=payload["description"],
                              amount=Decimal(str(payload["amount"])))
    db.add(invoice)
    await db.flush()
    revenue = await account(db, tenant_id, "4100", "Clinical service revenue", "income")
    receivable = await account(db, tenant_id, "1100", "Patient receivables", "asset")
    journal = JournalEntry(tenant_id=tenant_id, reference_type="clinical_invoice",
                           reference_id=invoice.id, description=invoice.description)
    if payload.get("invoice_journal_id"):
        journal.id = uuid.UUID(str(payload["invoice_journal_id"]))
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=receivable.id,
                       debit=invoice.amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=revenue.id,
                       debit=0, credit=invoice.amount))
    db.add(Receivable(tenant_id=tenant_id, reference=f"CL-{invoice.id}",
                      description=invoice.description, amount=invoice.amount,
                      branch_id=getattr(invoice, "branch_id", None),
                      source_type="clinical_invoice", source_id=invoice.id,
                      source_journal_entry_id=journal.id))
    await audit(db, tenant_id, "clinical_invoice.created", "clinical_invoice", str(invoice.id),
                {"patient_id": str(invoice.patient_id), "amount": str(invoice.amount)}, device_id)
    return invoice


async def pay_clinical_invoice(db: AsyncSession, tenant_id: uuid.UUID,
                               invoice_id: uuid.UUID, amount, device_id: str,
                               payment_journal_id: uuid.UUID | str | None = None,
                               receipt_account_code: str = "1000",
                               receipt_account_name: str = "Cash",
                               receipt_account_type: str = "asset"):
    invoice = await db.scalar(select(ClinicalInvoice).where(
        ClinicalInvoice.id == invoice_id, ClinicalInvoice.tenant_id == tenant_id).with_for_update())
    if payment_journal_id:
        existing_journal = await db.get(JournalEntry, uuid.UUID(str(payment_journal_id)))
        if existing_journal:
            if existing_journal.tenant_id != tenant_id or existing_journal.reference_id != invoice_id:
                raise ValueError("invoice payment id belongs to a different transaction")
            if not invoice:
                raise ValueError("clinical invoice not found")
            return invoice
    if (not invoice or not await clinical_invoice_is_collectible(db, tenant_id, invoice)
            or amount <= 0 or invoice.paid_amount + amount > invoice.amount):
        raise ValueError("invalid clinical invoice payment")
    invoice.paid_amount += amount
    invoice.status = "paid" if invoice.paid_amount >= invoice.amount else "partially_paid"
    receipt_account = await account(db, tenant_id, receipt_account_code,
                                    receipt_account_name, receipt_account_type)
    receivable = await account(db, tenant_id, "1100", "Patient receivables", "asset")
    journal = JournalEntry(tenant_id=tenant_id, reference_type="clinical_invoice_payment",
                           reference_id=invoice.id, description="Clinical invoice payment")
    if payment_journal_id:
        journal.id = uuid.UUID(str(payment_journal_id))
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=receipt_account.id,
                       debit=amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=receivable.id,
                       debit=0, credit=amount))
    ledger = await db.scalar(select(Receivable).where(
        Receivable.tenant_id == tenant_id, Receivable.source_type == "clinical_invoice",
        Receivable.source_id == invoice.id,
        Receivable.status.in_(("open", "partially_paid")),
    ).with_for_update())
    if ledger:
        ledger.received_amount += amount
        ledger.status = "paid" if ledger.received_amount >= ledger.amount else "partially_paid"
    await audit(db, tenant_id, "clinical_invoice.paid", "clinical_invoice", str(invoice.id),
                {"amount": str(amount), "status": invoice.status}, device_id)
    if invoice.status == "paid":
        await authorize_invoice(db, tenant_id, invoice_kind="clinical", invoice_id=invoice.id,
                                source="settled_invoice", device_id=device_id)
    else:
        await release_hmo_coverages_after_invoice_payment(
            db, tenant_id, invoice_kind="clinical", invoice_id=invoice.id,
            device_id=device_id,
        )
    return invoice


async def patient_wallet_snapshot(db: AsyncSession, tenant_id: uuid.UUID,
                                  patient_id: uuid.UUID) -> tuple[PatientWallet | None, list[PatientWalletTransaction]]:
    """Read a patient's tenant wallet without silently creating a balance."""
    wallet = await db.scalar(select(PatientWallet).where(
        PatientWallet.tenant_id == tenant_id, PatientWallet.patient_id == patient_id,
    ))
    if not wallet:
        return None, []
    transactions = (await db.scalars(select(PatientWalletTransaction).where(
        PatientWalletTransaction.tenant_id == tenant_id,
        PatientWalletTransaction.wallet_id == wallet.id,
    ).order_by(PatientWalletTransaction.created_at.desc()).limit(100))).all()
    return wallet, transactions


async def credit_patient_wallet(db: AsyncSession, tenant_id: uuid.UUID, *, patient_id: uuid.UUID,
                                amount: Decimal, description: str, user_id: uuid.UUID,
                                device_id: str) -> PatientWallet:
    """Credit a wallet only after staff has received real funds at a till/bank.

    This is intentionally a billing action, never an unaudited patient portal
    self-top-up.  The corresponding entry is cash/bank debit and wallet
    liability credit, so a wallet balance is never treated as revenue.
    """
    if amount <= 0:
        raise ValueError("wallet credit amount must be positive")
    patient = await _patient(db, tenant_id, patient_id)
    wallet = await db.scalar(select(PatientWallet).where(
        PatientWallet.tenant_id == tenant_id, PatientWallet.patient_id == patient.id,
    ).with_for_update())
    if not wallet:
        wallet = PatientWallet(tenant_id=tenant_id, patient_id=patient.id, balance=Decimal("0"))
        db.add(wallet)
        await db.flush()
    if not wallet.active:
        raise ValueError("patient wallet is inactive")
    wallet.balance += amount
    transaction = PatientWalletTransaction(
        tenant_id=tenant_id, wallet_id=wallet.id, patient_id=patient.id, amount=amount,
        balance_after=wallet.balance, transaction_type="credit", description=description,
        created_by_user_id=user_id,
    )
    db.add(transaction)
    await db.flush()
    cash = await account(db, tenant_id, "1000", "Cash", "asset")
    # 2310 keeps prepaid wallet balances separate from 2300 net salary payable
    # (M4 remediation): the two liabilities must never commingle in one
    # control account.
    liability = await account(db, tenant_id, "2310", "Patient wallet liability", "liability",
                              is_system=True, allow_manual_posting=False)
    journal = JournalEntry(tenant_id=tenant_id, reference_type="patient_wallet_credit",
                           reference_id=transaction.id, description=f"Patient wallet credit: {description}")
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=cash.id, debit=amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=liability.id, debit=0, credit=amount))
    await audit(db, tenant_id, "patient_wallet.credited", "patient_wallet", str(wallet.id), {
        "patient_id": str(patient.id), "amount": str(amount), "balance": str(wallet.balance),
        "transaction_id": str(transaction.id),
    }, device_id)
    return wallet


async def void_clinical_invoice(db: AsyncSession, tenant_id: uuid.UUID, invoice_id: uuid.UUID,
                                reason: str, device_id: str) -> ClinicalInvoice:
    """Void an unpaid clinical invoice with a mirrored reversal journal (M6).

    Lab, radiology, and generic invoices share this path. Paid or partially
    paid invoices cannot be voided here: money has already moved, so the
    correction belongs to the payment workflow or a reviewed journal.
    """
    invoice = await db.scalar(select(ClinicalInvoice).where(
        ClinicalInvoice.id == invoice_id, ClinicalInvoice.tenant_id == tenant_id).with_for_update())
    if not invoice or invoice.status == "voided":
        raise ValueError("clinical invoice not found")
    if Decimal(invoice.paid_amount or 0) > 0:
        raise ValueError("a paid or partially paid invoice cannot be voided; "
                         "refund it through the payment workflow")
    if not reason or not reason.strip():
        raise ValueError("a reason is required to void an invoice")
    ledger = await db.scalar(select(Receivable).where(
        Receivable.tenant_id == tenant_id, Receivable.source_type == "clinical_invoice",
        Receivable.source_id == invoice.id).with_for_update())
    original = None
    if ledger and ledger.source_journal_entry_id:
        original = await db.scalar(select(JournalEntry).where(
            JournalEntry.id == ledger.source_journal_entry_id,
            JournalEntry.tenant_id == tenant_id).with_for_update())
    if not original:
        original = await db.scalar(select(JournalEntry).where(
            JournalEntry.tenant_id == tenant_id, JournalEntry.reference_type == "clinical_invoice",
            JournalEntry.reference_id == invoice.id).with_for_update())
    if not original:
        raise ValueError("the recognition journal for this invoice is missing")
    if original.reversed_by_id:
        raise ValueError("this invoice has already been voided")
    lines = (await db.scalars(select(JournalLine).where(
        JournalLine.journal_entry_id == original.id))).all()
    if not lines:
        raise ValueError("the recognition journal has no lines to reverse")
    reversal = JournalEntry(tenant_id=tenant_id, reference_type="clinical_invoice_void",
                            reference_id=invoice.id,
                            description=f"Void invoice: {invoice.description}"[:240],
                            posted=True, posted_at=datetime.now(timezone.utc),
                            approval_status="approved", reversal_of_id=original.id,
                            reversal_reason=reason.strip())
    db.add(reversal)
    await db.flush()
    for line in lines:
        db.add(JournalLine(journal_entry_id=reversal.id, account_id=line.account_id,
                           debit=line.credit, credit=line.debit))
    original.reversed_by_id = reversal.id
    original.reversal_reason = reason.strip()
    invoice.status = "voided"
    if ledger:
        ledger.status = "voided"
    await audit(db, tenant_id, "clinical_invoice.voided", "clinical_invoice", str(invoice.id),
                {"reversal_journal_id": str(reversal.id)}, device_id, reason=reason.strip())
    return invoice


async def pay_clinical_invoice_from_wallet(db: AsyncSession, tenant_id: uuid.UUID, *,
                                           patient_id: uuid.UUID, invoice_id: uuid.UUID,
                                           requested_amount: Decimal | None, user_id: uuid.UUID,
                                           device_id: str) -> tuple[ClinicalInvoice, PatientWallet]:
    """Settle a patient's own clinical invoice using their prepaid balance."""
    invoice = await db.scalar(select(ClinicalInvoice).where(
        ClinicalInvoice.id == invoice_id, ClinicalInvoice.tenant_id == tenant_id,
        ClinicalInvoice.patient_id == patient_id,
    ).with_for_update())
    if not invoice or not await clinical_invoice_is_collectible(db, tenant_id, invoice):
        raise ValueError("clinical invoice not found")
    outstanding = invoice.amount - invoice.paid_amount
    if outstanding <= 0:
        raise ValueError("clinical invoice is already paid")
    wallet = await db.scalar(select(PatientWallet).where(
        PatientWallet.tenant_id == tenant_id, PatientWallet.patient_id == patient_id,
        PatientWallet.active.is_(True),
    ).with_for_update())
    if not wallet:
        raise ValueError("your patient wallet has no available balance")
    amount = requested_amount or min(wallet.balance, outstanding)
    if amount <= 0 or amount > outstanding or amount > wallet.balance:
        raise ValueError("wallet balance is not enough for that payment")
    # This posts debit to the prepaid-wallet liability and credit to the
    # patient's receivable, while preserving the standard release workflow.
    paid = await pay_clinical_invoice(
        db, tenant_id, invoice.id, amount, device_id,
        receipt_account_code="2310", receipt_account_name="Patient wallet liability",
        receipt_account_type="liability",
    )
    wallet.balance -= amount
    transaction = PatientWalletTransaction(
        tenant_id=tenant_id, wallet_id=wallet.id, patient_id=patient_id, amount=-amount,
        balance_after=wallet.balance, transaction_type="invoice_payment",
        description=f"Payment for {invoice.description}", invoice_id=invoice.id,
        created_by_user_id=user_id,
    )
    db.add(transaction)
    await db.flush()
    await audit(db, tenant_id, "patient_wallet.invoice_paid", "patient_wallet", str(wallet.id), {
        "patient_id": str(patient_id), "invoice_id": str(invoice.id), "amount": str(amount),
        "balance": str(wallet.balance), "transaction_id": str(transaction.id),
    }, device_id)
    return paid, wallet

async def refund_patient_wallet(db: AsyncSession, tenant_id: uuid.UUID, *, patient_id: uuid.UUID,
                                amount: Decimal, reason: str, user_id: uuid.UUID,
                                device_id: str) -> PatientWallet:
    if amount <= 0:
        raise ValueError("refund amount must be positive")
    wallet = await db.scalar(select(PatientWallet).where(
        PatientWallet.tenant_id == tenant_id, PatientWallet.patient_id == patient_id).with_for_update())
    if not wallet or amount > wallet.balance:
        raise ValueError("refund amount exceeds the available wallet balance")
    wallet.balance -= amount
    transaction = PatientWalletTransaction(tenant_id=tenant_id, wallet_id=wallet.id, patient_id=patient_id,
        amount=-amount, balance_after=wallet.balance, transaction_type="refund", description=reason,
        created_by_user_id=user_id)
    db.add(transaction); await db.flush()
    liability = await account(db, tenant_id, "2310", "Patient wallet liability", "liability",
                              is_system=True, allow_manual_posting=False)
    cash = await account(db, tenant_id, "1000", "Cash", "asset")
    journal = JournalEntry(tenant_id=tenant_id, reference_type="patient_wallet_refund", reference_id=transaction.id,
                           description=f"Patient wallet refund: {reason}")
    db.add(journal); await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=liability.id, debit=amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=cash.id, debit=0, credit=amount))
    await audit(db, tenant_id, "patient_wallet.refunded", "patient_wallet", str(wallet.id),
                {"patient_id": str(patient_id), "amount": str(amount), "reason": reason,
                 "transaction_id": str(transaction.id)}, device_id)
    return wallet
