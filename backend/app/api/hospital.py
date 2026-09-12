import hashlib
import hmac
import json
import secrets
import uuid
from urllib.parse import urlencode, urlsplit, urlunsplit, parse_qsl
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

import httpx
from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response, StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.config import settings
from app.core.security import CurrentActor, assert_branch_access, current_actor, hash_password, verify_password
from app.db.session import get_db
from app.models.catalog import Product
from app.models.clinical import Encounter, Patient, PatientContact, PatientDocument, PharmacyInvoice, Prescription, PrescriptionLine
from app.models.organization import Branch, Employee, Tenant, TenantSettings
from app.models.user import TenantMembership, User
from app.models.hospital import Appointment, Admission, Bed, ClinicalInvoice, ClinicalPaymentAttempt, ConsultationFeePolicy, ConsultationNote, DiagnosticTest, EmergencyVisit, InternalConversation, InternalConversationParticipant, InternalMessage, InternalNotification, LabOrder, LabQualityControl, LabSpecimen, MedicationAdministration, MaternityRecord, NewbornRecord, NursingNote, PatientAllergy, PatientArrival, PatientCommunication, PatientPortalDependentAccess, PatientPortalSubmission, PatientProblem, PatientRefillRequest, PatientTelemedicineVisit, PatientWellnessGoal, PatientWallet, PatientWalletTransaction, PaymentWebhookReceipt, ProviderSchedule, RadiologyOrder, Referral, ServiceAuthorization, TheatreBooking, TreatmentPlan, VitalSign, Ward
from app.schemas.clinical import InvoicePayment, InvoiceVoidCreate
from app.schemas.hospital import (
    AdmissionCreate,
    AppointmentCreate,
    AppointmentAssignmentCreate,
    AppointmentStatusUpdate,
    AllergyCreate,
    BedCreate,
    ClinicalInvoiceCreate,
    ClinicalStatusUpdate,
    DischargeCreate,
    LabOrderCreate,
    DiagnosticTestCreate,
    LabOrderStatusUpdate,
    LabResultUpdate,
    NursingNoteCreate,
    ConsultationNoteCreate,
    PatientProblemCreate,
    TreatmentPlanCreate,
    EmergencyVisitCreate,
    EmergencyOverrideCreate,
    EmergencyOverrideReconcile,
    HmoProviderSettings,
    HmoServiceCoverageVerify,
    HmoTenantSettings,
    ManualPaymentSubmission,
    ManualPaymentVerification,
    EmergencyStatusUpdate,
    MedicationAdministrationCreate,
    MedicationAdministrationStatusUpdate,
    LabSpecimenCreate,
    LabSpecimenStatusUpdate,
    LabQualityControlCreate,
    TheatreBookingCreate,
    TheatreBookingStatusUpdate,
    MaternityRecordCreate,
    NewbornRecordCreate,
    PatientCommunicationCreate,
    PatientCommunicationStatusUpdate,
    PatientPortalProfileUpdate,
    PatientPortalStaffReply,
    DependentPortalAccessCreate,
    RefillRequestCreate,
    RefillRequestReview,
    CommunicationProviderSettings,
    CommunicationTemplates,
    PaymentGatewaySettings,
    PatientPortalCheckout,
    ConsultationFeePolicyUpdate,
    PatientPortalAccountCreate,
    PatientWalletCredit,
    PatientWalletRefund,
    PatientWalletPinUpdate,
    PatientWalletInvoicePayment,
    PatientWalletFundingCheckout,
    InternalConversationCreate,
    InternalMessageCreate,
    ReferralCreate,
    ReferralStatusUpdate,
    ProviderScheduleCreate,
    RadiologyOrderCreate,
    RadiologyReportUpdate,
    VitalSignCreate,
    WardCreate,
)
from app.services.hospital import (
    add_nursing_note,
    admit_patient,
    check_in_appointment,
    clinical_invoice_is_collectible,
    clinician_availability,
    clinical_invoice_branch_ids,
    close_encounter,
    cancel_appointment_billing,
    create_bed,
    create_diagnostic_test,
    create_appointment,
    assign_appointment_clinician,
    set_consultation_fee,
    add_allergy,
    add_consultation_note,
    create_referral,
    create_clinical_invoice,
    create_lab_order,
    create_radiology_order,
    create_ward,
    discharge_patient,
    pay_clinical_invoice,
    void_clinical_invoice,
    report_radiology,
    record_vitals,
    review_lab_result,
    result_lab_order,
    update_lab_order_status,
    update_hmo_tenant_settings,
    validate_lab_result,
    update_appointment_status,
    credit_patient_wallet,
    patient_wallet_snapshot,
    pay_clinical_invoice_from_wallet,
    refund_patient_wallet,
)
from app.services.local_replication import (
    allowed_local_branches,
    assert_local_branch_scope,
    edge_mode_enabled,
    enqueue_local_command,
)
from app.services.service_authorization import (
    assert_service_released,
    authorization_for_service,
    grant_emergency_override,
    reconcile_emergency_override,
    verify_hmo_service_coverage,
)
from app.services.manual_clinical_payments import submit_transfer, verify_transfer
from app.services.audit import audit
from app.services.privacy import record_clinical_access
from app.services.security import issue_security_token
from app.services.tenant_secret_crypto import decrypt_tenant_secret, encrypt_tenant_secret

router = APIRouter(prefix="/hospital", tags=["hospital"])


async def _record_patient_detail_read(db: AsyncSession, actor: CurrentActor,
                                      patient_id: uuid.UUID, purpose: str,
                                      fields: tuple[str, ...]) -> None:
    patient = await db.scalar(select(Patient).where(
        Patient.id == patient_id, Patient.tenant_id == actor.tenant_id,
        Patient.active.is_(True),
    ))
    if not patient:
        raise HTTPException(404, "patient not found")
    await record_clinical_access(db, actor.tenant_id, patient.id, actor.user_id,
                                 "record.partial_read", purpose, fields)


def _may_read_locked_service(actor: CurrentActor, ordered_by: uuid.UUID | None) -> bool:
    """Treating clinician/admins may read an order they own; operational roles may not."""
    return actor.user_id == ordered_by or actor.role in {
        "owner", "admin", "hospital_administrator",
    } or actor.is_platform_administrator


async def _authorization_branch_id(db: AsyncSession, authorization: ServiceAuthorization) -> uuid.UUID | None:
    if authorization.service_type == "appointment":
        appointment = await db.get(Appointment, authorization.service_id)
        return appointment.branch_id if appointment and appointment.tenant_id == authorization.tenant_id else None
    encounter = await db.get(Encounter, authorization.encounter_id) if authorization.encounter_id else None
    return encounter.branch_id if encounter and encounter.tenant_id == authorization.tenant_id else None


def _tenant_hmo_settings(settings: TenantSettings | None) -> HmoTenantSettings:
    """Return a safe default if legacy tenant settings are incomplete."""
    raw = (settings.feature_flags or {}).get("hmo", {}) if settings else {}
    try:
        return HmoTenantSettings.model_validate(raw)
    except ValueError:
        return HmoTenantSettings()


def _communication_templates(value: dict | None) -> dict[str, str]:
    """Return complete, safe defaults for the supported tenant templates."""
    saved = (value or {}).get("templates", {})
    try:
        return CommunicationTemplates.model_validate(saved).model_dump()
    except ValueError:
        return CommunicationTemplates().model_dump()


def _render_communication_template(value: dict | None, key: str, **variables: str) -> str:
    template = _communication_templates(value).get(key, "")
    # Replace only documented placeholders. Unknown text remains literal and
    # can never pull an unintended patient field into an SMS or email.
    for name in ("patient_name", "scheduled_for", "activation_url"):
        template = template.replace("{" + name + "}", variables.get(name, ""))
    return template


@router.post("/providers/schedules")
async def create_provider_schedule(data: ProviderScheduleCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.appointments.manage")
    clinician = await db.scalar(select(Employee).where(Employee.user_id == data.clinician_id, Employee.tenant_id == actor.tenant_id, Employee.active.is_(True)))
    if not clinician:
        raise HTTPException(404, "active clinician not found")
    if data.branch_id:
        assert_branch_access(actor, data.branch_id)
    if data.schedule_type == "working" and (data.weekday is None or not data.start_time or not data.end_time):
        raise HTTPException(422, "working schedules require weekday, start_time, and end_time")
    try:
        start = time.fromisoformat(data.start_time) if data.start_time else None
        end = time.fromisoformat(data.end_time) if data.end_time else None
    except ValueError as error:
        raise HTTPException(422, "invalid time format") from error
    if data.schedule_type == "working" and start and end and end <= start:
        raise HTTPException(422, "working schedule end time must be after the start time")
    record = ProviderSchedule(tenant_id=actor.tenant_id, clinician_id=data.clinician_id, branch_id=data.branch_id,
                              weekday=data.weekday, start_time=start, end_time=end, effective_from=data.effective_from,
                              effective_to=data.effective_to, schedule_type=data.schedule_type)
    db.add(record); await db.commit()
    return {"id": str(record.id), "clinician_id": str(record.clinician_id), "weekday": record.weekday,
            "start_time": start.isoformat() if start else None, "end_time": end.isoformat() if end else None,
            "schedule_type": record.schedule_type}


@router.get("/providers/schedules")
async def list_provider_schedules(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.appointments.read")
    rows = (await db.execute(select(ProviderSchedule, Employee).join(Employee, Employee.user_id == ProviderSchedule.clinician_id).where(ProviderSchedule.tenant_id == actor.tenant_id, ProviderSchedule.active.is_(True)).order_by(Employee.name, ProviderSchedule.weekday))).all()
    return [{"id": str(row.id), "clinician_id": str(row.clinician_id), "clinician_name": employee.name,
             "weekday": row.weekday, "start_time": row.start_time.isoformat() if row.start_time else None,
             "end_time": row.end_time.isoformat() if row.end_time else None, "schedule_type": row.schedule_type,
             "effective_from": row.effective_from.isoformat() if row.effective_from else None,
             "effective_to": row.effective_to.isoformat() if row.effective_to else None} for row, employee in rows]


@router.delete("/providers/schedules/{schedule_id}", status_code=204)
async def retire_provider_schedule(schedule_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.appointments.manage")
    record = await db.scalar(select(ProviderSchedule).where(
        ProviderSchedule.id == schedule_id, ProviderSchedule.tenant_id == actor.tenant_id,
    ))
    if not record:
        raise HTTPException(404, "provider schedule not found")
    if record.branch_id:
        assert_branch_access(actor, record.branch_id)
    record.active = False
    await db.commit()


def appointment_response(appointment: Appointment, patient: Patient | None = None):
    authorization = getattr(appointment, "_service_authorization", None)
    return {
        "id": str(appointment.id), "patient_id": str(appointment.patient_id),
        "patient_name": patient.full_name if patient else None,
        "branch_id": str(appointment.branch_id),
        "clinician_id": str(appointment.clinician_id) if appointment.clinician_id else None,
        "preferred_clinician_id": str(appointment.preferred_clinician_id) if appointment.preferred_clinician_id else None,
        "clinician_name": getattr(appointment, "_clinician_name", None),
        "encounter_id": str(appointment.encounter_id) if appointment.encounter_id else None,
        "scheduled_for": appointment.scheduled_for.isoformat(),
        "duration_minutes": appointment.duration_minutes, "reason": appointment.reason,
        "status": appointment.status, "cancellation_reason": appointment.cancellation_reason,
        "checked_in_at": appointment.checked_in_at.isoformat() if appointment.checked_in_at else None,
        "consultation_invoice_id": str(appointment.consultation_invoice_id) if appointment.consultation_invoice_id else None,
        "service_authorization_id": str(authorization.id) if authorization else None,
        "authorization_status": authorization.status if authorization else "pending",
        "locked": not bool(authorization and authorization.status in {"authorized", "emergency_authorized"}),
    }


@router.get("/billing/consultation-fee")
async def get_consultation_fee(actor: CurrentActor = Depends(current_actor),
                               db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.appointments.read")
    policy = await db.scalar(select(ConsultationFeePolicy).where(
        ConsultationFeePolicy.tenant_id == actor.tenant_id,
        ConsultationFeePolicy.active.is_(True),
    ).order_by(ConsultationFeePolicy.effective_from.desc()))
    if not policy:
        return {"configured": False}
    return {"configured": True, "id": str(policy.id), "amount": str(policy.amount),
            "currency": policy.currency, "effective_from": policy.effective_from.isoformat()}


@router.put("/billing/consultation-fee")
async def update_consultation_fee(data: ConsultationFeePolicyUpdate,
                                  actor: CurrentActor = Depends(current_actor),
                                  db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.billing.approve")
    policy = await set_consultation_fee(
        db, actor.tenant_id, amount=data.amount, currency=data.currency,
        configured_by=actor.user_id, device_id=str(actor.user_id),
    )
    await db.commit()
    return {"id": str(policy.id), "amount": str(policy.amount), "currency": policy.currency,
            "effective_from": policy.effective_from.isoformat()}


@router.post("/appointments")
async def book_appointment(data: AppointmentCreate, actor: CurrentActor = Depends(current_actor),
                           db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.appointments.manage")
    if edge_mode_enabled():
        raise HTTPException(422, "appointment booking requires connection to the central clinical system")
    if actor.role != "patient":
        assert_branch_access(actor, data.branch_id)
    try:
        appointment = await create_appointment(
            db, actor.tenant_id, actor.user_id, data.model_dump(mode="json"), str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    patient = await db.get(Patient, data.patient_id)
    destination = _preferred_patient_external_destination(patient) if patient else None
    if patient and destination:
        tenant_settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
        communication_settings = (tenant_settings.feature_flags or {}).get("communications", {}) if tenant_settings else {}
        db.add(PatientCommunication(tenant_id=actor.tenant_id, patient_id=patient.id,
                                    communication_type="appointment_reminder", channel=destination[0],
                                    recipient=destination[1], message=_render_communication_template(
                                        communication_settings, "appointment_reminder", patient_name=patient.full_name,
                                        scheduled_for=data.scheduled_for.isoformat())) )
    await db.commit()
    return appointment_response(appointment)


@router.get("/appointments")
async def list_appointments(actor: CurrentActor = Depends(current_actor),
                            db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.appointments.read")
    query = select(Appointment, Patient, Employee).join(
        Patient, Patient.id == Appointment.patient_id).outerjoin(
        Employee, Employee.user_id == Appointment.clinician_id).where(Appointment.tenant_id == actor.tenant_id)
    if actor.branch_ids:
        query = query.where(Appointment.branch_id.in_(actor.branch_ids))
    rows = (await db.execute(query.order_by(Appointment.scheduled_for.desc()))).all()
    result = []
    for appointment, patient, clinician in rows:
        appointment._clinician_name = clinician.name if clinician else None
        appointment._service_authorization = await authorization_for_service(
            db, actor.tenant_id, "appointment", appointment.id)
        result.append(appointment_response(appointment, patient))
    return result


@router.get("/providers")
async def list_hospital_providers(actor: CurrentActor = Depends(current_actor),
                                  db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.appointments.read")
    query = select(Employee).where(
        Employee.tenant_id == actor.tenant_id,
        Employee.active.is_(True),
        Employee.employment_status == "active",
    )
    if actor.branch_ids:
        query = query.where(Employee.branch_id.in_(actor.branch_ids))
    employees = (await db.scalars(query.order_by(Employee.name))).all()
    providers = [item for item in employees if item.user_id and (
        (item.job_title and any(word in item.job_title.lower() for word in ("doctor", "physician", "clinician", "nurse")))
        or item.role.lower() in {"doctor", "clinician", "nurse", "medical_officer"}
    )]
    return [{"id": str(item.user_id), "employee_id": str(item.id), "name": item.name,
             "job_title": item.job_title, "department": item.department,
             "branch_id": str(item.branch_id) if item.branch_id else None} for item in providers]


@router.get("/providers/{clinician_id}/availability")
async def provider_availability(
    clinician_id: uuid.UUID,
    branch_id: uuid.UUID,
    scheduled_for: datetime,
    duration_minutes: int = Query(default=30, ge=5, le=480),
    actor: CurrentActor = Depends(current_actor),
    db: AsyncSession = Depends(get_db),
):
    """Preview a provider's working-hours, leave, branch, and slot availability."""
    await authorize(db, actor, "hospital.appointments.read")
    assert_branch_access(actor, branch_id)
    if scheduled_for.tzinfo is None:
        scheduled_for = scheduled_for.replace(tzinfo=timezone.utc)
    return await clinician_availability(
        db, actor.tenant_id, branch_id=branch_id, clinician_id=clinician_id,
        scheduled_for=scheduled_for, duration_minutes=duration_minutes,
    )


@router.post("/appointments/{appointment_id}/status")
async def change_appointment_status(appointment_id: uuid.UUID, data: AppointmentStatusUpdate,
                                    actor: CurrentActor = Depends(current_actor),
                                    db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.appointments.manage")
    if edge_mode_enabled():
        raise HTTPException(422, "appointment changes require connection to the central clinical system")
    appointment = await db.get(Appointment, appointment_id)
    if not appointment or appointment.tenant_id != actor.tenant_id:
        raise HTTPException(404, "appointment not found")
    assert_branch_access(actor, appointment.branch_id)
    try:
        appointment = await update_appointment_status(
            db, actor.tenant_id, appointment_id, data.status, data.cancellation_reason,
            str(actor.user_id))
        if data.status in {"cancelled", "no_show"}:
            await cancel_appointment_billing(
                db, actor.tenant_id, appointment=appointment,
                reason=data.cancellation_reason or ("Cancelled by staff" if data.status == "cancelled" else "No show"), actor_id=actor.user_id,
                device_id=str(actor.user_id),
            )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return appointment_response(appointment)


@router.post("/appointments/{appointment_id}/assign")
async def assign_appointment(appointment_id: uuid.UUID, data: AppointmentAssignmentCreate,
                             actor: CurrentActor = Depends(current_actor),
                             db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.appointments.manage")
    if edge_mode_enabled():
        raise HTTPException(422, "appointment assignment requires connection to the central clinical system")
    appointment = await db.get(Appointment, appointment_id)
    if not appointment or appointment.tenant_id != actor.tenant_id:
        raise HTTPException(404, "appointment not found")
    assert_branch_access(actor, appointment.branch_id)
    try:
        appointment = await assign_appointment_clinician(
            db, actor.tenant_id, appointment_id=appointment_id, clinician_id=data.clinician_id,
            device_id=str(actor.user_id),
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return appointment_response(appointment)


@router.post("/appointments/{appointment_id}/check-in")
async def check_in(appointment_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.appointments.manage")
    if edge_mode_enabled():
        raise HTTPException(422, "appointment check-in requires connection to the central clinical system")
    appointment = await db.get(Appointment, appointment_id)
    if not appointment or appointment.tenant_id != actor.tenant_id:
        raise HTTPException(404, "appointment not found")
    assert_branch_access(actor, appointment.branch_id)
    try:
        appointment, encounter = await check_in_appointment(
            db, actor.tenant_id, actor.user_id, appointment_id, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    response = appointment_response(appointment)
    response["encounter_id"] = str(encounter.id) if encounter else None
    return response


@router.post("/clinical/vitals")
async def record_patient_vitals(data: VitalSignCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    try:
        record = await record_vitals(db, actor.tenant_id, actor.user_id, data.model_dump(mode="json"), str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(record.id), "patient_id": str(record.patient_id), "recorded_at": record.recorded_at.isoformat()}


@router.get("/clinical/vitals/{patient_id}")
async def list_patient_vitals(patient_id: uuid.UUID, purpose: str = Query(min_length=2, max_length=240),
                               actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.read")
    await _record_patient_detail_read(db, actor, patient_id, purpose, ("vitals",))
    rows = (await db.scalars(select(VitalSign).where(VitalSign.tenant_id == actor.tenant_id, VitalSign.patient_id == patient_id).order_by(VitalSign.recorded_at.desc()).limit(100))).all()
    await db.commit()
    return [{"id": str(row.id), "encounter_id": str(row.encounter_id) if row.encounter_id else None, "recorded_at": row.recorded_at.isoformat(), "temperature_c": str(row.temperature_c) if row.temperature_c is not None else None, "pulse_bpm": row.pulse_bpm, "respiratory_rate": row.respiratory_rate, "systolic_bp": row.systolic_bp, "diastolic_bp": row.diastolic_bp, "oxygen_saturation": str(row.oxygen_saturation) if row.oxygen_saturation is not None else None, "weight_kg": str(row.weight_kg) if row.weight_kg is not None else None, "notes": row.notes} for row in rows]


@router.post("/clinical/allergies")
async def record_allergy(data: AllergyCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    try:
        record = await add_allergy(db, actor.tenant_id, actor.user_id, data.model_dump(mode="json"), str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(record.id), "patient_id": str(record.patient_id), "allergen": record.allergen, "reaction": record.reaction, "severity": record.severity, "active": record.active}


@router.get("/clinical/allergies/{patient_id}")
async def list_allergies(patient_id: uuid.UUID, purpose: str = Query(min_length=2, max_length=240),
                         actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.read")
    await _record_patient_detail_read(db, actor, patient_id, purpose, ("allergies",))
    rows = (await db.scalars(select(PatientAllergy).where(PatientAllergy.tenant_id == actor.tenant_id, PatientAllergy.patient_id == patient_id, PatientAllergy.active.is_(True)).order_by(PatientAllergy.created_at.desc()))).all()
    await db.commit()
    return [{"id": str(row.id), "allergen": row.allergen, "reaction": row.reaction, "severity": row.severity} for row in rows]


@router.post("/clinical/consultation-notes")
async def create_consultation_note(data: ConsultationNoteCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    try:
        record = await add_consultation_note(db, actor.tenant_id, actor.user_id, data.model_dump(mode="json"), str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(record.id), "patient_id": str(record.patient_id), "encounter_id": str(record.encounter_id)}


@router.get("/clinical/consultation-notes/{encounter_id}")
async def list_consultation_notes(encounter_id: uuid.UUID, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.read")
    rows = (await db.scalars(select(ConsultationNote).where(ConsultationNote.tenant_id == actor.tenant_id, ConsultationNote.encounter_id == encounter_id).order_by(ConsultationNote.created_at.desc()))).all()
    return [{"id": str(row.id), "patient_id": str(row.patient_id), "subjective": row.subjective, "objective": row.objective, "assessment": row.assessment, "plan": row.plan, "created_at": row.created_at.isoformat()} for row in rows]


@router.post("/clinical/problems")
async def create_patient_problem(data: PatientProblemCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    patient = await db.scalar(select(Patient).where(Patient.id == data.patient_id, Patient.tenant_id == actor.tenant_id, Patient.active.is_(True)))
    if not patient:
        raise HTTPException(404, "patient not found")
    record = PatientProblem(tenant_id=actor.tenant_id, recorded_by=actor.user_id, **data.model_dump())
    db.add(record); await db.commit()
    return {"id": str(record.id), "patient_id": str(record.patient_id), "description": record.description, "status": record.status}


@router.get("/clinical/problems/{patient_id}")
async def list_patient_problems(patient_id: uuid.UUID, purpose: str = Query(min_length=2, max_length=240),
                                actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.read")
    await _record_patient_detail_read(db, actor, patient_id, purpose, ("problems",))
    rows = (await db.scalars(select(PatientProblem).where(PatientProblem.tenant_id == actor.tenant_id, PatientProblem.patient_id == patient_id).order_by(PatientProblem.created_at.desc()))).all()
    await db.commit()
    return [{"id": str(row.id), "description": row.description, "status": row.status, "onset_date": row.onset_date.isoformat() if row.onset_date else None, "encounter_id": str(row.encounter_id) if row.encounter_id else None} for row in rows]


@router.post("/clinical/treatment-plans")
async def create_treatment_plan(data: TreatmentPlanCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    patient = await db.scalar(select(Patient).where(Patient.id == data.patient_id, Patient.tenant_id == actor.tenant_id, Patient.active.is_(True)))
    if not patient:
        raise HTTPException(404, "patient not found")
    plan = TreatmentPlan(tenant_id=actor.tenant_id, recorded_by=actor.user_id, **data.model_dump())
    db.add(plan); await db.commit()
    return {"id": str(plan.id), "status": plan.status}


@router.get("/clinical/treatment-plans/{patient_id}")
async def list_treatment_plans(patient_id: uuid.UUID, purpose: str = Query(min_length=2, max_length=240),
                               actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.read")
    await _record_patient_detail_read(db, actor, patient_id, purpose, ("treatment_plans",))
    rows = (await db.scalars(select(TreatmentPlan).where(TreatmentPlan.tenant_id == actor.tenant_id, TreatmentPlan.patient_id == patient_id).order_by(TreatmentPlan.created_at.desc()))).all()
    await db.commit()
    return [{"id": str(row.id), "goals": row.goals, "instructions": row.instructions, "follow_up_date": row.follow_up_date.isoformat() if row.follow_up_date else None, "status": row.status} for row in rows]


@router.post("/emergency/visits")
async def create_emergency_visit(data: EmergencyVisitCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    patient = await db.scalar(select(Patient).where(Patient.id == data.patient_id, Patient.tenant_id == actor.tenant_id, Patient.active.is_(True)))
    if not patient:
        raise HTTPException(404, "patient not found")
    visit = EmergencyVisit(tenant_id=actor.tenant_id, recorded_by=actor.user_id, **data.model_dump())
    db.add(visit); await db.commit()
    return {"id": str(visit.id), "patient_id": str(visit.patient_id), "status": visit.status, "triage_level": visit.triage_level}


@router.get("/emergency/visits")
async def list_emergency_visits(purpose: str = Query(min_length=2, max_length=240),
                                actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.read")
    rows = (await db.execute(select(EmergencyVisit, Patient).join(Patient, Patient.id == EmergencyVisit.patient_id).where(EmergencyVisit.tenant_id == actor.tenant_id).order_by(EmergencyVisit.created_at.desc()))).all()
    for _, patient in rows:
        await record_clinical_access(
            db, actor.tenant_id, patient.id, actor.user_id, "emergency_visit.read", purpose,
            fields=("emergency_triage", "chief_complaint", "assessment", "disposition"),
        )
    await db.commit()
    return [{"id": str(visit.id), "patient_id": str(patient.id), "patient_name": patient.full_name, "triage_level": visit.triage_level, "chief_complaint": visit.chief_complaint, "assessment": visit.assessment, "status": visit.status, "disposition": visit.disposition} for visit, patient in rows]


@router.post("/emergency/visits/{visit_id}/status")
async def update_emergency_status(visit_id: uuid.UUID, data: EmergencyStatusUpdate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    visit = await db.scalar(select(EmergencyVisit).where(EmergencyVisit.id == visit_id, EmergencyVisit.tenant_id == actor.tenant_id))
    if not visit:
        raise HTTPException(404, "emergency visit not found")
    visit.status = data.status; visit.disposition = data.disposition
    await db.commit()
    return {"id": str(visit.id), "status": visit.status, "disposition": visit.disposition}


@router.post("/medications/administrations")
async def create_medication_administration(data: MedicationAdministrationCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.nursing.document")
    patient = await db.scalar(select(Patient).where(Patient.id == data.patient_id, Patient.tenant_id == actor.tenant_id, Patient.active.is_(True)))
    if not patient:
        raise HTTPException(404, "patient not found")
    record = MedicationAdministration(tenant_id=actor.tenant_id, **data.model_dump())
    db.add(record); await db.commit()
    return {"id": str(record.id), "status": record.status}


@router.get("/medications/administrations")
async def list_medication_administrations(purpose: str = Query(min_length=2, max_length=240, pattern=r"\S"),
                                         actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.nursing.document")
    rows = (await db.execute(select(MedicationAdministration, Patient).join(Patient, Patient.id == MedicationAdministration.patient_id).where(MedicationAdministration.tenant_id == actor.tenant_id, Patient.tenant_id == actor.tenant_id).order_by(MedicationAdministration.scheduled_at.desc()).limit(200))).all()
    for patient_id in {patient.id for _, patient in rows}:
        await record_clinical_access(
            db, actor.tenant_id, patient_id, actor.user_id, "medication_administration.read", purpose.strip(),
            fields=("patient_name", "medication_name", "dose", "scheduled_at", "status", "notes"),
        )
    await db.commit()
    return [{"id": str(row.id), "patient_name": patient.full_name, "medication_name": row.medication_name, "dose": row.dose, "scheduled_at": row.scheduled_at.isoformat(), "status": row.status, "notes": row.notes} for row, patient in rows]


@router.post("/medications/administrations/{administration_id}/status")
async def update_medication_administration(administration_id: uuid.UUID, data: MedicationAdministrationStatusUpdate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.nursing.document")
    record = await db.scalar(select(MedicationAdministration).where(MedicationAdministration.id == administration_id, MedicationAdministration.tenant_id == actor.tenant_id))
    if not record:
        raise HTTPException(404, "medication administration not found")
    record.status = data.status; record.notes = data.notes; record.administered_by = actor.user_id if data.status == "administered" else record.administered_by
    await db.commit()
    return {"id": str(record.id), "status": record.status}


@router.post("/clinical/referrals")
async def create_patient_referral(data: ReferralCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    try:
        record = await create_referral(db, actor.tenant_id, actor.user_id, data.model_dump(mode="json"), str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(record.id), "patient_id": str(record.patient_id), "referred_to": record.referred_to, "status": record.status}


@router.get("/clinical/referrals")
async def list_referrals(purpose: str = Query(min_length=2, max_length=240, pattern=r"\S"),
                         actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.read")
    rows = (await db.execute(select(Referral, Patient).join(Patient, Patient.id == Referral.patient_id).where(Referral.tenant_id == actor.tenant_id, Patient.tenant_id == actor.tenant_id).order_by(Referral.created_at.desc()))).all()
    for patient_id in {patient.id for _, patient in rows}:
        await record_clinical_access(
            db, actor.tenant_id, patient_id, actor.user_id, "referral.read", purpose.strip(),
            fields=("patient_name", "referred_to", "reason", "urgency", "status", "notes"),
        )
    await db.commit()
    return [{"id": str(row.id), "patient_id": str(patient.id), "patient_name": patient.full_name, "referred_to": row.referred_to, "reason": row.reason, "urgency": row.urgency, "status": row.status, "notes": row.notes} for row, patient in rows]


@router.post("/clinical/referrals/{referral_id}/status")
async def update_referral_status(referral_id: uuid.UUID, data: ReferralStatusUpdate,
                                 actor: CurrentActor = Depends(current_actor),
                                 db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    referral = await db.scalar(select(Referral).where(
        Referral.id == referral_id, Referral.tenant_id == actor.tenant_id))
    if not referral:
        raise HTTPException(404, "referral not found")
    referral.status = data.status
    await db.commit()
    return {"id": str(referral.id), "status": referral.status}


@router.post("/wards")
async def add_ward(data: WardCreate, actor: CurrentActor = Depends(current_actor),
                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.wards.manage")
    assert_branch_access(actor, data.branch_id)
    branch_ids = [str(data.branch_id)]
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["ward_id"] = str(uuid.uuid4())
    try:
        ward = await create_ward(db, actor.tenant_id, payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "hospital.ward.create", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return {"id": str(ward.id), "name": ward.name, "branch_id": str(ward.branch_id)}


@router.post("/beds")
async def add_bed(data: BedCreate, actor: CurrentActor = Depends(current_actor),
                  db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.wards.manage")
    ward = await db.scalar(select(Ward).where(
        Ward.id == data.ward_id, Ward.tenant_id == actor.tenant_id, Ward.active.is_(True)))
    if not ward:
        raise HTTPException(404, "ward not found")
    assert_branch_access(actor, ward.branch_id)
    branch_ids = [str(ward.branch_id)]
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["bed_id"] = str(uuid.uuid4())
    try:
        bed = await create_bed(db, actor.tenant_id, payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "hospital.bed.create", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return {"id": str(bed.id), "ward_id": str(bed.ward_id), "bed_number": bed.bed_number,
            "status": bed.status}


@router.get("/wards")
async def list_wards(actor: CurrentActor = Depends(current_actor),
                     db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.wards.manage")
    query = select(Ward).where(Ward.tenant_id == actor.tenant_id, Ward.active.is_(True))
    if actor.branch_ids:
        query = query.where(Ward.branch_id.in_(actor.branch_ids))
    wards = (await db.scalars(query.order_by(Ward.name))).all()
    return [{"id": str(item.id), "branch_id": str(item.branch_id), "name": item.name,
             "ward_type": item.ward_type} for item in wards]


@router.get("/beds")
async def list_beds(actor: CurrentActor = Depends(current_actor),
                    db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.wards.manage")
    query = select(Bed).join(Ward, Ward.id == Bed.ward_id).where(Bed.tenant_id == actor.tenant_id)
    if actor.branch_ids:
        query = query.where(Ward.branch_id.in_(actor.branch_ids))
    beds = (await db.scalars(query)).all()
    return [{"id": str(item.id), "ward_id": str(item.ward_id),
             "bed_number": item.bed_number, "status": item.status} for item in beds]


@router.get("/admissions/clinicians")
async def list_admitting_clinicians(actor: CurrentActor = Depends(current_actor),
                                    db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.admissions.manage")
    query = select(Employee).where(
        Employee.tenant_id == actor.tenant_id,
        Employee.active.is_(True),
        Employee.employment_status == "active",
        Employee.user_id.is_not(None),
    )
    if actor.branch_ids:
        query = query.where(Employee.branch_id.in_(actor.branch_ids))
    employees = (await db.scalars(query.order_by(Employee.name))).all()
    clinicians = [item for item in employees if (
        item.job_title and any(word in item.job_title.lower() for word in ("doctor", "consultant", "physician", "medical officer"))
    ) or item.role.lower() in {"doctor", "clinician", "medical_officer"}]
    return [{"id": str(item.user_id), "name": item.name, "job_title": item.job_title} for item in clinicians]


@router.post("/admissions")
async def admit(data: AdmissionCreate, actor: CurrentActor = Depends(current_actor),
                db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.admissions.manage")
    ward = await db.scalar(select(Ward).join(Bed, Bed.ward_id == Ward.id).where(
        Bed.id == data.bed_id, Bed.tenant_id == actor.tenant_id, Bed.status == "available"))
    if not ward or ward.id != data.ward_id:
        raise HTTPException(404, "bed not found or unavailable")
    assert_branch_access(actor, ward.branch_id)
    branch_ids = [str(ward.branch_id)]
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["admission_id"] = str(uuid.uuid4())
        payload["admitted_by"] = str(actor.user_id)
    try:
        admission = await admit_patient(db, actor.tenant_id, actor.user_id,
                                        payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "hospital.admission.create",
                                    actor.user_id, branch_ids, payload)
    await db.commit()
    return {"id": str(admission.id), "patient_id": str(admission.patient_id),
            "bed_id": str(admission.bed_id), "status": admission.status}


@router.get("/admissions")
async def list_admissions(actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.admissions.manage")
    query = select(Admission, Patient, Bed, Ward, Employee).join(
        Patient, Patient.id == Admission.patient_id).join(
        Bed, Bed.id == Admission.bed_id).join(
        Ward, Ward.id == Bed.ward_id).outerjoin(
        Employee, Employee.user_id == Admission.admitting_clinician_id).where(Admission.tenant_id == actor.tenant_id)
    if actor.branch_ids:
        query = query.where(Ward.branch_id.in_(actor.branch_ids))
    rows = (await db.execute(query.order_by(Admission.admitted_at.desc()))).all()
    return [{"id": str(admission.id), "patient_id": str(patient.id),
             "patient_number": patient.patient_number, "patient_name": patient.full_name,
             "bed_id": str(bed.id), "bed_number": bed.bed_number, "ward_id": str(ward.id),
             "ward_name": ward.name, "ward_type": ward.ward_type,
             "admitting_clinician_id": str(admission.admitting_clinician_id) if admission.admitting_clinician_id else None,
             "admitting_clinician_name": clinician.name if clinician else None,
             "status": admission.status, "reason": admission.reason,
             "admission_type": admission.admission_type,
             "provisional_diagnosis": admission.provisional_diagnosis,
             "payment_type": admission.payment_type,
             "referring_doctor": admission.referring_doctor,
             "expected_length_of_stay_days": admission.expected_length_of_stay_days,
             "attendant_name": admission.attendant_name,
             "attendant_phone": admission.attendant_phone,
             "attendant_relationship": admission.attendant_relationship,
             "admitted_at": admission.admitted_at.isoformat(),
             "discharged_at": admission.discharged_at.isoformat()
             if admission.discharged_at else None} for admission, patient, bed, ward, clinician in rows]


@router.post("/admissions/{admission_id}/discharge")
async def discharge(admission_id: uuid.UUID, data: DischargeCreate,
                    actor: CurrentActor = Depends(current_actor),
                    db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.admissions.manage")
    ward = await db.scalar(select(Ward).join(Bed, Bed.ward_id == Ward.id).join(
        Admission, Admission.bed_id == Bed.id).where(
            Admission.id == admission_id, Admission.tenant_id == actor.tenant_id))
    if not ward:
        raise HTTPException(404, "active admission not found")
    assert_branch_access(actor, ward.branch_id)
    branch_ids = [str(ward.branch_id)]
    assert_local_branch_scope(branch_ids)
    try:
        admission = await discharge_patient(db, actor.tenant_id, admission_id,
                                            data.notes, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(
            db, actor.tenant_id, "hospital.admission.discharge", actor.user_id, branch_ids,
            {"admission_id": str(admission_id), "notes": data.notes})
    patient = await db.get(Patient, admission.patient_id)
    destination = _preferred_patient_external_destination(patient) if patient else None
    if patient and destination:
        tenant_settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
        communication_settings = (tenant_settings.feature_flags or {}).get("communications", {}) if tenant_settings else {}
        db.add(PatientCommunication(tenant_id=actor.tenant_id, patient_id=patient.id,
                                    communication_type="discharge_reminder", channel=destination[0],
                                    recipient=destination[1],
                                    message=_render_communication_template(
                                        communication_settings, "discharge_reminder", patient_name=patient.full_name)))
    await db.commit()
    return {"id": str(admission.id), "status": admission.status,
            "discharged_at": admission.discharged_at.isoformat()}


@router.post("/nursing-notes")
async def add_note(data: NursingNoteCreate, actor: CurrentActor = Depends(current_actor),
                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.nursing.document")
    branch_ids: list[str] = []
    if data.admission_id:
        ward = await db.scalar(select(Ward).join(Bed, Bed.ward_id == Ward.id).join(
            Admission, Admission.bed_id == Bed.id).where(
                Admission.id == data.admission_id, Admission.tenant_id == actor.tenant_id))
        if not ward:
            raise HTTPException(404, "admission not found")
        assert_branch_access(actor, ward.branch_id)
        branch_ids = [str(ward.branch_id)]
    elif edge_mode_enabled():
        raise HTTPException(422, "admission_id is required for a store-local nursing note")
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["nursing_note_id"] = str(uuid.uuid4())
        payload["nurse_id"] = str(actor.user_id)
    try:
        note = await add_nursing_note(db, actor.tenant_id, actor.user_id,
                                      payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "hospital.nursing_note.create",
                                    actor.user_id, branch_ids, payload)
    await db.commit()
    return {"id": str(note.id), "patient_id": str(note.patient_id), "note_type": note.note_type}


@router.get("/nursing-notes")
async def list_nursing_notes(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.nursing.document")
    rows = (await db.execute(select(NursingNote, Patient).join(Patient, Patient.id == NursingNote.patient_id).where(NursingNote.tenant_id == actor.tenant_id).order_by(NursingNote.created_at.desc()).limit(200))).all()
    return [{"id": str(note.id), "patient_id": str(patient.id), "patient_name": patient.full_name,
             "admission_id": str(note.admission_id) if note.admission_id else None,
             "note_type": note.note_type, "content": note.content, "created_at": note.created_at.isoformat()} for note, patient in rows]


@router.post("/lab/orders")
async def order_lab(data: LabOrderCreate, actor: CurrentActor = Depends(current_actor),
                    db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.order")
    branch_ids: list[str] = []
    if data.encounter_id:
        encounter = await db.get(Encounter, data.encounter_id)
        if not encounter or encounter.tenant_id != actor.tenant_id or not encounter.branch_id:
            raise HTTPException(404, "branch-scoped encounter not found")
        assert_branch_access(actor, encounter.branch_id)
        branch_ids = [str(encounter.branch_id)]
    else:
        raise HTTPException(422, "encounter_id is required for a billable laboratory order")
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    orders = []
    try:
        for test_catalog_id in data.selected_test_catalog_ids:
            order_payload = {**payload, "test_catalog_id": str(test_catalog_id), "test_catalog_ids": []}
            if edge_mode_enabled():
                order_payload["lab_order_id"] = str(uuid.uuid4())
                order_payload["ordered_by"] = str(actor.user_id)
            orders.append(await create_lab_order(
                db, actor.tenant_id, actor.user_id, order_payload, str(actor.user_id)))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        for order in orders:
            await enqueue_local_command(
                db, actor.tenant_id, "hospital.lab_order.create", actor.user_id, branch_ids,
                {**payload, "test_catalog_id": str(order.test_catalog_id), "test_catalog_ids": [],
                 "lab_order_id": str(order.id), "ordered_by": str(actor.user_id)})
    await db.commit()
    return {"orders": [{"id": str(order.id), "test_name": order.test_name, "status": order.status,
                        "charge_amount": str(order.charge_amount), "invoice_id": str(order.invoice_id)}
                       for order in orders]}


@router.get("/lab/catalog")
async def list_lab_catalog(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.read")
    rows = (await db.scalars(select(DiagnosticTest).where(
        DiagnosticTest.tenant_id == actor.tenant_id, DiagnosticTest.department == "laboratory",
        DiagnosticTest.active.is_(True)).order_by(DiagnosticTest.name))).all()
    return [{"id": str(item.id), "code": item.code, "name": item.name,
             "specimen_type": item.specimen_type, "standard_price": str(item.standard_price),
             "turnaround_hours": item.turnaround_hours, "result_template": item.result_template} for item in rows]


@router.post("/lab/catalog")
async def create_lab_catalog_test(data: DiagnosticTestCreate, actor: CurrentActor = Depends(current_actor),
                                  db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.catalog.manage")
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["test_id"] = str(uuid.uuid4())
    try:
        item = await create_diagnostic_test(db, actor.tenant_id, payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(
            db, actor.tenant_id, "hospital.lab_catalog.create", actor.user_id,
            sorted(allowed_local_branches()), payload)
    await db.commit()
    return {"id": str(item.id), "code": item.code, "name": item.name,
            "standard_price": str(item.standard_price)}


@router.get("/lab/orders")
async def list_lab_orders(actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.read")
    query = select(LabOrder, Patient).join(
        Patient, Patient.id == LabOrder.patient_id).outerjoin(
        Encounter, Encounter.id == LabOrder.encounter_id).where(LabOrder.tenant_id == actor.tenant_id)
    if actor.branch_ids:
        query = query.where(Encounter.branch_id.in_(actor.branch_ids))
    rows = (await db.execute(query.order_by(LabOrder.created_at.desc()))).all()
    response = []
    for order, patient in rows:
        authorization = await authorization_for_service(db, actor.tenant_id, "lab_order", order.id)
        released = bool(authorization and authorization.status in {"authorized", "emergency_authorized"})
        # A laboratory queue may identify a waiting patient, but cannot disclose
        # requested tests, diagnosis, or result content before release.
        if not released and not _may_read_locked_service(actor, order.ordered_by):
            response.append({
                "id": str(order.id), "patient_id": str(patient.id),
                "patient_number": patient.patient_number, "status": "awaiting_clearance",
                "authorization_status": authorization.status if authorization else "pending",
                "locked": True,
            })
            continue
        response.append({"id": str(order.id), "patient_id": str(patient.id),
                         "patient_name": patient.full_name, "test_name": order.test_name,
                         "test_code": order.test_code, "specimen_type": order.specimen_type,
                         "provisional_diagnosis": order.provisional_diagnosis,
                         "priority": order.priority, "status": order.status,
                         "result": order.result, "resulted_at": order.resulted_at.isoformat() if order.resulted_at else None,
                         "validated_at": order.validated_at.isoformat() if order.validated_at else None,
                         "reviewed_at": order.reviewed_at.isoformat() if order.reviewed_at else None,
                         "reviewed_by": str(order.reviewed_by) if order.reviewed_by else None,
                         "charge_amount": str(order.charge_amount),
                         "invoice_id": str(order.invoice_id) if order.invoice_id else None,
                         "authorization_status": authorization.status if authorization else "pending",
                         "locked": not released})
    return response


@router.post("/service-authorizations/emergency-override")
async def emergency_override(data: EmergencyOverrideCreate,
                             actor: CurrentActor = Depends(current_actor),
                             db: AsyncSession = Depends(get_db)):
    """Release a named service for immediate care while creating a billing debt."""
    await authorize(db, actor, "hospital.appointments.manage")
    await authorize(db, actor, "hospital.emergency_override")
    if data.service_type == "appointment":
        service = await db.scalar(select(Appointment).where(
            Appointment.id == data.service_id, Appointment.tenant_id == actor.tenant_id))
        branch_id = service.branch_id if service else None
    elif data.service_type == "lab_order":
        service = await db.scalar(select(LabOrder).where(
            LabOrder.id == data.service_id, LabOrder.tenant_id == actor.tenant_id))
        encounter = await db.get(Encounter, service.encounter_id) if service and service.encounter_id else None
        branch_id = encounter.branch_id if encounter else None
    else:
        service = await db.scalar(select(Prescription).where(
            Prescription.id == data.service_id, Prescription.tenant_id == actor.tenant_id))
        encounter = await db.get(Encounter, service.encounter_id) if service and service.encounter_id else None
        branch_id = encounter.branch_id if encounter else None
    if not service or not branch_id:
        raise HTTPException(404, "branch-scoped protected service not found")
    assert_branch_access(actor, branch_id)
    try:
        authorization = await grant_emergency_override(
            db, actor.tenant_id, service_type=data.service_type, service_id=data.service_id,
            actor_id=actor.user_id, reason=data.reason, device_id=str(actor.user_id),
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(authorization.id), "service_type": authorization.service_type,
            "service_id": str(authorization.service_id), "status": authorization.status,
            "billing_status": "reconciliation_due"}


@router.post("/service-authorizations/{authorization_id}/reconcile-emergency")
async def reconcile_emergency(authorization_id: uuid.UUID, data: EmergencyOverrideReconcile,
                              actor: CurrentActor = Depends(current_actor),
                              db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.billing.post")
    authorization = await db.scalar(select(ServiceAuthorization).where(
        ServiceAuthorization.id == authorization_id,
        ServiceAuthorization.tenant_id == actor.tenant_id,
    ))
    branch_id = await _authorization_branch_id(db, authorization) if authorization else None
    if not authorization or not branch_id:
        raise HTTPException(404, "emergency authorization not found")
    assert_branch_access(actor, branch_id)
    try:
        record = await reconcile_emergency_override(
            db, actor.tenant_id, authorization_id=authorization_id, actor_id=actor.user_id,
            billing_status=data.billing_status, note=data.reconciliation_note,
            device_id=str(actor.user_id),
        )
    except ValueError as error:
        raise HTTPException(404, str(error)) from error
    await db.commit()
    return {"service_authorization_id": str(record.service_authorization_id),
            "billing_status": record.billing_status,
            "reconciled_at": record.reconciled_at.isoformat() if record.reconciled_at else None}


@router.get("/service-authorizations/hmo-worklist")
async def hmo_worklist(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    """Pending billable services that can be released by tenant-configured HMO cover."""
    await authorize(db, actor, "hospital.billing.approve")
    authorizations = (await db.scalars(select(ServiceAuthorization).where(
        ServiceAuthorization.tenant_id == actor.tenant_id,
        ServiceAuthorization.status == "pending",
    ).order_by(ServiceAuthorization.created_at.asc()))).all()
    rows = []
    for authorization in authorizations:
        branch_id = await _authorization_branch_id(db, authorization)
        if not branch_id:
            continue
        try:
            assert_branch_access(actor, branch_id)
        except HTTPException:
            continue
        patient = await db.get(Patient, authorization.patient_id)
        invoice = await db.get(ClinicalInvoice, authorization.clinical_invoice_id) if authorization.clinical_invoice_id else None
        pharmacy_invoice = await db.get(PharmacyInvoice, authorization.pharmacy_invoice_id) if authorization.pharmacy_invoice_id else None
        charge = invoice or pharmacy_invoice
        if not charge:
            continue
        descriptions = {
            "appointment": "Consultation",
            "lab_order": "Laboratory service",
            "prescription": "Pharmacy service",
        }
        rows.append({
            "id": str(authorization.id), "service_type": authorization.service_type,
            "description": getattr(charge, "description", None) or descriptions.get(authorization.service_type, "Clinical service"),
            "patient_name": patient.full_name if patient else "Patient",
            "patient_number": patient.patient_number if patient else None,
            "amount": str(charge.amount), "currency": getattr(charge, "currency", "NGN"),
        })
    return {"authorizations": rows}


@router.put("/service-authorizations/{authorization_id}/hmo-coverage")
async def verify_hmo_coverage(authorization_id: uuid.UUID, data: HmoServiceCoverageVerify,
                              actor: CurrentActor = Depends(current_actor),
                              db: AsyncSession = Depends(get_db)):
    """Record service-specific HMO evidence; manual verification is supported."""
    await authorize(db, actor, "hospital.billing.approve")
    authorization = await db.scalar(select(ServiceAuthorization).where(
        ServiceAuthorization.id == authorization_id,
        ServiceAuthorization.tenant_id == actor.tenant_id,
    ))
    branch_id = await _authorization_branch_id(db, authorization) if authorization else None
    if not authorization or not branch_id:
        raise HTTPException(404, "branch-scoped service authorization not found")
    assert_branch_access(actor, branch_id)
    settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
    hmo_settings = _tenant_hmo_settings(settings)
    if not hmo_settings.enabled:
        raise HTTPException(409, "HMO cover is not enabled for this tenant")
    configured_provider = next((provider for provider in hmo_settings.providers
                                if provider.active and provider.name.casefold() == data.provider_name.strip().casefold()), None)
    if not configured_provider:
        raise HTTPException(400, "select an active HMO provider configured for this tenant")
    if data.verification_method not in hmo_settings.verification_methods:
        raise HTTPException(400, "this HMO verification method is not enabled for this tenant")
    if configured_provider.requires_pre_auth and not data.pre_auth_code:
        raise HTTPException(400, "this HMO provider requires a pre-authorization code")
    if configured_provider.requires_pre_auth:
        data.pre_auth_required = True
    try:
        coverage = await verify_hmo_service_coverage(
            db, actor.tenant_id, service_authorization_id=authorization_id,
            actor_id=actor.user_id, payload=data.model_dump(), device_id=str(actor.user_id),
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    refreshed = await db.get(ServiceAuthorization, authorization_id)
    return {
        "id": str(coverage.id), "service_authorization_id": str(authorization_id),
        "enrollee_verified": coverage.enrollee_verified,
        "service_covered": coverage.service_covered,
        "pre_auth_required": coverage.pre_auth_required,
        "patient_copay_amount": str(coverage.patient_copay_amount),
        "hmo_covered_amount": str(coverage.hmo_covered_amount),
        "authorization_status": refreshed.status if refreshed else "pending",
    }


@router.post("/lab/orders/{order_id}/status")
async def change_lab_order_status(order_id: uuid.UUID, data: LabOrderStatusUpdate,
                                  actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.perform")
    order_record = await db.get(LabOrder, order_id)
    if not order_record or order_record.tenant_id != actor.tenant_id:
        raise HTTPException(404, "laboratory order not found")
    if not order_record.encounter_id:
        raise HTTPException(422, "laboratory order is not linked to a clinical encounter")
    encounter = await db.get(Encounter, order_record.encounter_id)
    if not encounter or not encounter.branch_id:
        raise HTTPException(422, "laboratory order is not linked to a branch-scoped encounter")
    assert_branch_access(actor, encounter.branch_id)
    try:
        order = await update_lab_order_status(db, actor.tenant_id, actor.user_id, order_id, data.status, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(order.id), "status": order.status}


@router.post("/lab/orders/{order_id}/result")
async def result_lab(order_id: uuid.UUID, data: LabResultUpdate,
                     actor: CurrentActor = Depends(current_actor),
                     db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.perform")
    order_record = await db.get(LabOrder, order_id)
    if not order_record or order_record.tenant_id != actor.tenant_id:
        raise HTTPException(404, "laboratory order not found")
    branch_ids: list[str] = []
    if order_record.encounter_id:
        encounter = await db.get(Encounter, order_record.encounter_id)
        if not encounter or not encounter.branch_id:
            raise HTTPException(422, "laboratory order is not linked to a branch-scoped encounter")
        assert_branch_access(actor, encounter.branch_id)
        branch_ids = [str(encounter.branch_id)]
    elif edge_mode_enabled():
        raise HTTPException(422, "store-local laboratory results require a branch-scoped encounter")
    assert_local_branch_scope(branch_ids)
    try:
        order = await result_lab_order(db, actor.tenant_id, actor.user_id, order_id,
                                       data.result, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(
            db, actor.tenant_id, "hospital.lab_order.result", actor.user_id, branch_ids,
            {"lab_order_id": str(order_id), "result": data.result})
    await db.commit()
    return {"id": str(order.id), "status": order.status, "result": order.result}


@router.post("/lab/orders/{order_id}/validate")
async def validate_lab(order_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                       db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.result.validate")
    order_record = await db.get(LabOrder, order_id)
    if not order_record or order_record.tenant_id != actor.tenant_id:
        raise HTTPException(404, "laboratory order not found")
    if not order_record.encounter_id:
        raise HTTPException(422, "laboratory order is not linked to a clinical encounter")
    encounter = await db.get(Encounter, order_record.encounter_id)
    if not encounter or not encounter.branch_id:
        raise HTTPException(422, "laboratory order is not linked to a branch-scoped encounter")
    assert_branch_access(actor, encounter.branch_id)
    try:
        order = await validate_lab_result(db, actor.tenant_id, actor.user_id, order_id, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    notification_user_id = order.ordered_by
    if order.ordered_by:
        db.add(InternalNotification(tenant_id=actor.tenant_id, user_id=order.ordered_by,
                                    title="Laboratory result validated",
                                    message=f"{order.test_name} for your patient is ready for clinical review.",
                                    severity="info"))
    await db.commit()
    if notification_user_id:
        from app.services.realtime import publish_user_event
        await publish_user_event(actor.tenant_id, notification_user_id, "notification", {
            "kind": "laboratory_result_validated", "order_id": str(order.id),
        })
    return {"id": str(order.id), "status": order.status, "validated_at": order.validated_at.isoformat() if order.validated_at else None}


@router.post("/lab/orders/{order_id}/review")
async def review_lab(order_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                     db: AsyncSession = Depends(get_db)):
    """Let the treating clinician acknowledge a validated diagnostic result."""
    await authorize(db, actor, "hospital.lab.review")
    order_record = await db.get(LabOrder, order_id)
    if not order_record or order_record.tenant_id != actor.tenant_id:
        raise HTTPException(404, "laboratory order not found")
    if not order_record.encounter_id:
        raise HTTPException(422, "laboratory order is not linked to a clinical encounter")
    encounter = await db.get(Encounter, order_record.encounter_id)
    if not encounter or not encounter.branch_id:
        raise HTTPException(422, "laboratory order is not linked to a branch-scoped encounter")
    assert_branch_access(actor, encounter.branch_id)
    if edge_mode_enabled():
        raise HTTPException(422, "laboratory review requires connection to the central clinical system")
    try:
        order = await review_lab_result(db, actor.tenant_id, actor.user_id, order_id, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(order.id), "status": order.status,
            "reviewed_at": order.reviewed_at.isoformat() if order.reviewed_at else None}


@router.post("/encounters/{encounter_id}/close")
async def close_clinical_encounter(encounter_id: uuid.UUID, data: ClinicalStatusUpdate,
                                   actor: CurrentActor = Depends(current_actor),
                                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    try:
        encounter = await close_encounter(db, actor.tenant_id, encounter_id,
                                          data.notes, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(encounter.id), "status": encounter.status}


@router.get("/encounters")
async def list_encounters(actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    query = select(Encounter, Patient).join(
        Patient, Patient.id == Encounter.patient_id).where(Encounter.tenant_id == actor.tenant_id)
    if actor.branch_ids:
        query = query.where(Encounter.branch_id.in_(actor.branch_ids))
    rows = (await db.execute(query.order_by(Encounter.created_at.desc()))).all()
    return [{"id": str(encounter.id), "patient_id": str(patient.id),
             "patient_name": patient.full_name, "encounter_type": encounter.encounter_type,
             "status": encounter.status, "diagnosis": encounter.diagnosis,
             "notes": encounter.notes} for encounter, patient in rows]


@router.post("/lab/specimens")
async def create_lab_specimen(data: LabSpecimenCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.perform")
    order = await db.scalar(select(LabOrder).where(LabOrder.id == data.lab_order_id, LabOrder.tenant_id == actor.tenant_id))
    if not order:
        raise HTTPException(404, "laboratory order not found")
    try:
        await assert_service_released(db, actor.tenant_id, "lab_order", order.id)
    except ValueError as error:
        raise HTTPException(403, str(error)) from error
    existing = await db.scalar(select(LabSpecimen).where(LabSpecimen.lab_order_id == order.id, LabSpecimen.tenant_id == actor.tenant_id))
    if existing:
        return {"id": str(existing.id), "accession_number": existing.accession_number, "status": existing.status}
    specimen = LabSpecimen(tenant_id=actor.tenant_id, lab_order_id=order.id, accession_number=f"ACC-{uuid.uuid4().hex[:10].upper()}", specimen_type=data.specimen_type)
    db.add(specimen); await db.commit()
    return {"id": str(specimen.id), "accession_number": specimen.accession_number, "status": specimen.status}


@router.get("/lab/specimens")
async def list_lab_specimens(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.read")
    rows = (await db.execute(select(LabSpecimen, LabOrder, Patient).join(LabOrder, LabOrder.id == LabSpecimen.lab_order_id).join(Patient, Patient.id == LabOrder.patient_id).where(LabSpecimen.tenant_id == actor.tenant_id).order_by(LabSpecimen.created_at.desc()))).all()
    response = []
    for specimen, order, patient in rows:
        authorization = await authorization_for_service(db, actor.tenant_id, "lab_order", order.id)
        released = bool(authorization and authorization.status in {"authorized", "emergency_authorized"})
        if not released and not _may_read_locked_service(actor, order.ordered_by):
            response.append({"id": str(specimen.id), "lab_order_id": str(order.id),
                             "patient_number": patient.patient_number,
                             "status": "awaiting_clearance", "locked": True})
            continue
        response.append({"id": str(specimen.id), "lab_order_id": str(order.id),
                         "patient_name": patient.full_name, "test_name": order.test_name,
                         "accession_number": specimen.accession_number, "specimen_type": specimen.specimen_type,
                         "status": specimen.status, "collected_at": specimen.collected_at.isoformat() if specimen.collected_at else None,
                         "rejection_reason": specimen.rejection_reason, "locked": not released})
    return response


@router.post("/lab/specimens/{specimen_id}/status")
async def update_lab_specimen(specimen_id: uuid.UUID, data: LabSpecimenStatusUpdate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.perform")
    specimen = await db.scalar(select(LabSpecimen).where(LabSpecimen.id == specimen_id, LabSpecimen.tenant_id == actor.tenant_id))
    if not specimen:
        raise HTTPException(404, "specimen not found")
    order = await db.scalar(select(LabOrder).where(
        LabOrder.id == specimen.lab_order_id, LabOrder.tenant_id == actor.tenant_id))
    if not order:
        raise HTTPException(404, "laboratory order not found")
    try:
        await assert_service_released(db, actor.tenant_id, "lab_order", order.id)
    except ValueError as error:
        raise HTTPException(403, str(error)) from error
    specimen.status = data.status; specimen.rejection_reason = data.rejection_reason
    if data.status == "collected":
        from datetime import datetime, timezone
        specimen.collected_at = datetime.now(timezone.utc); specimen.collected_by = actor.user_id
    await db.commit()
    return {"id": str(specimen.id), "status": specimen.status}


@router.post("/lab/quality-controls")
async def create_lab_quality_control(data: LabQualityControlCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.perform")
    record = LabQualityControl(tenant_id=actor.tenant_id, performed_by=actor.user_id, **data.model_dump())
    db.add(record); await db.commit()
    return {"id": str(record.id), "test_name": record.test_name, "status": record.status}


@router.get("/lab/quality-controls")
async def list_lab_quality_controls(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.lab.read")
    rows = (await db.scalars(select(LabQualityControl).where(LabQualityControl.tenant_id == actor.tenant_id).order_by(LabQualityControl.created_at.desc()).limit(200))).all()
    return [{"id": str(row.id), "test_name": row.test_name, "control_level": row.control_level, "result": row.result, "status": row.status, "notes": row.notes, "created_at": row.created_at.isoformat()} for row in rows]


@router.post("/radiology/orders/{order_id}/approve")
async def approve_radiology_report(order_id: uuid.UUID, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.radiology.perform")
    order = await db.get(RadiologyOrder, order_id)
    if not order or order.tenant_id != actor.tenant_id:
        raise HTTPException(404, "radiology order not found")
    if not order.report:
        raise HTTPException(422, "radiology report must be entered before approval")
    was_approved = bool(order.approved_at)
    order.status = "approved"; order.approved_by = actor.user_id; order.approved_at = datetime.now(timezone.utc)
    if not was_approved:
        db.add(PatientCommunication(tenant_id=actor.tenant_id, patient_id=order.patient_id,
                                    communication_type="radiology_report_ready", channel="in_app",
                                    recipient=str(order.patient_id), status="sent", sent_at=order.approved_at,
                                    message=f"Your {order.study_name} report has been approved and is now available in the patient portal."))
    await db.commit()
    return {"id": str(order.id), "status": order.status, "approved_at": order.approved_at.isoformat()}


@router.post("/theatre/bookings")
async def create_theatre_booking(data: TheatreBookingCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    patient = await db.scalar(select(Patient).where(Patient.id == data.patient_id, Patient.tenant_id == actor.tenant_id, Patient.active.is_(True)))
    if not patient:
        raise HTTPException(404, "patient not found")
    booking = TheatreBooking(tenant_id=actor.tenant_id, **data.model_dump())
    db.add(booking); await db.commit()
    return {"id": str(booking.id), "status": booking.status}


@router.get("/theatre/bookings")
async def list_theatre_bookings(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.read")
    rows = (await db.execute(select(TheatreBooking, Patient).join(Patient, Patient.id == TheatreBooking.patient_id).where(TheatreBooking.tenant_id == actor.tenant_id).order_by(TheatreBooking.scheduled_for.desc()))).all()
    return [{"id": str(row.id), "patient_name": patient.full_name, "procedure": row.procedure, "theatre_name": row.theatre_name, "scheduled_for": row.scheduled_for.isoformat(), "surgeon_id": str(row.surgeon_id) if row.surgeon_id else None, "status": row.status, "pre_op_notes": row.pre_op_notes, "post_op_notes": row.post_op_notes} for row, patient in rows]


@router.post("/theatre/bookings/{booking_id}/status")
async def update_theatre_booking(booking_id: uuid.UUID, data: TheatreBookingStatusUpdate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    booking = await db.scalar(select(TheatreBooking).where(TheatreBooking.id == booking_id, TheatreBooking.tenant_id == actor.tenant_id))
    if not booking:
        raise HTTPException(404, "theatre booking not found")
    booking.status = data.status; booking.post_op_notes = data.post_op_notes
    await db.commit()
    return {"id": str(booking.id), "status": booking.status}


@router.post("/maternity/records")
async def create_maternity_record(data: MaternityRecordCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    patient = await db.scalar(select(Patient).where(Patient.id == data.patient_id, Patient.tenant_id == actor.tenant_id, Patient.active.is_(True)))
    if not patient:
        raise HTTPException(404, "patient not found")
    record = MaternityRecord(tenant_id=actor.tenant_id, recorded_by=actor.user_id, **data.model_dump())
    db.add(record); await db.commit()
    return {"id": str(record.id), "record_type": record.record_type}


@router.get("/maternity/records")
async def list_maternity_records(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.read")
    rows = (await db.execute(select(MaternityRecord, Patient).join(Patient, Patient.id == MaternityRecord.patient_id).where(MaternityRecord.tenant_id == actor.tenant_id).order_by(MaternityRecord.visit_date.desc()))).all()
    return [{"id": str(row.id), "patient_name": patient.full_name, "record_type": row.record_type, "visit_date": row.visit_date.isoformat(), "gestational_weeks": row.gestational_weeks, "delivery_method": row.delivery_method, "notes": row.notes} for row, patient in rows]


@router.post("/maternity/newborns")
async def create_newborn(data: NewbornRecordCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage")
    patient = await db.scalar(select(Patient).where(Patient.id == data.mother_patient_id, Patient.tenant_id == actor.tenant_id, Patient.active.is_(True)))
    if not patient:
        raise HTTPException(404, "mother patient not found")
    record = NewbornRecord(tenant_id=actor.tenant_id, **data.model_dump())
    db.add(record); await db.commit()
    return {"id": str(record.id), "name": record.name, "birth_date": record.birth_date.isoformat()}


@router.get("/maternity/newborns")
async def list_newborns(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.read")
    rows = (await db.execute(select(NewbornRecord, Patient).join(Patient, Patient.id == NewbornRecord.mother_patient_id).where(NewbornRecord.tenant_id == actor.tenant_id).order_by(NewbornRecord.birth_date.desc()))).all()
    return [{"id": str(row.id), "mother_patient_id": str(patient.id), "mother_name": patient.full_name, "name": row.name, "sex": row.sex, "birth_date": row.birth_date.isoformat(), "birth_weight_kg": str(row.birth_weight_kg) if row.birth_weight_kg is not None else None, "notes": row.notes} for row, patient in rows]


@router.post("/communications")
async def create_patient_communication(data: PatientCommunicationCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    patient = await db.scalar(select(Patient).where(Patient.id == data.patient_id, Patient.tenant_id == actor.tenant_id, Patient.active.is_(True)))
    if not patient:
        raise HTTPException(404, "patient not found")
    if data.channel == "sms" and not patient.sms_notifications_enabled:
        raise HTTPException(422, "this patient has opted out of SMS notifications")
    if data.channel == "email" and not patient.email_notifications_enabled:
        raise HTTPException(422, "this patient has opted out of email notifications")
    record = PatientCommunication(tenant_id=actor.tenant_id, **data.model_dump())
    db.add(record); await db.commit()
    return {"id": str(record.id), "status": record.status}


@router.post("/webhooks/communications/twilio", include_in_schema=False)
async def receive_twilio_delivery_receipt(request: Request, db: AsyncSession = Depends(get_db)):
    """Record signed Twilio status callbacks without exposing a tenant route."""
    if not settings.twilio_auth_token or not settings.twilio_status_callback_url:
        raise HTTPException(404, "not found")
    form = {key: str(value) for key, value in (await request.form()).items()}
    signature = request.headers.get("X-Twilio-Signature", "")
    try:
        from twilio.request_validator import RequestValidator
        valid = RequestValidator(settings.twilio_auth_token).validate(
            settings.twilio_status_callback_url, form, signature,
        )
    except Exception:
        valid = False
    if not valid:
        raise HTTPException(404, "not found")
    provider_id = form.get("MessageSid", "")
    status = form.get("MessageStatus", "").lower()
    if not provider_id or status not in {"queued", "sending", "sent", "delivered", "failed", "undelivered"}:
        return Response(status_code=204)
    record = await db.scalar(select(PatientCommunication).where(
        PatientCommunication.provider_message_id == provider_id,
        PatientCommunication.channel == "sms",
    ))
    if not record:
        return Response(status_code=204)
    now = datetime.now(timezone.utc)
    record.delivery_status = status
    record.provider_event_at = now
    if status == "delivered":
        record.delivered_at = now
        record.failure_reason = None
    elif status in {"failed", "undelivered"}:
        record.failure_reason = f"Twilio delivery {status}" + (f" (code {form['ErrorCode']})" if form.get("ErrorCode") else "")
    await db.commit()
    return Response(status_code=204)


@router.get("/notifications")
async def list_internal_notifications(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    rows = (await db.scalars(select(InternalNotification).where(
        InternalNotification.tenant_id == actor.tenant_id,
        InternalNotification.user_id == actor.user_id,
        InternalNotification.title != "New direct message",
    ).order_by(InternalNotification.created_at.desc()).limit(50))).all()
    return [{"id": str(row.id), "title": row.title, "message": row.message, "severity": row.severity, "link": row.link, "read_at": row.read_at.isoformat() if row.read_at else None, "created_at": row.created_at.isoformat()} for row in rows]


def _preferred_patient_external_destination(patient: Patient) -> tuple[str, str] | None:
    """Choose only a contact method to which the patient has opted in."""
    if patient.sms_notifications_enabled and patient.phone:
        return "sms", patient.phone
    if patient.email_notifications_enabled and patient.email:
        return "email", patient.email
    return None


@router.get("/events/stream")
async def stream_live_events(actor: CurrentActor = Depends(current_actor)):
    """Authenticated SSE stream; authorization stays in the Bearer header."""
    from app.services.realtime import user_events

    async def event_stream():
        async for event in user_events(actor.tenant_id, actor.user_id):
            event_type = event.get("type", "message")
            yield f"event: {event_type}\ndata: {json.dumps(event, separators=(',', ':'))}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform", "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    })


async def _message_patient(actor: CurrentActor, db: AsyncSession) -> Patient | None:
    if actor.role != "patient":
        return None
    user = await db.get(User, actor.user_id)
    patient = await db.get(Patient, user.patient_id) if user and user.patient_id else None
    if not patient or patient.tenant_id != actor.tenant_id:
        raise HTTPException(403, "patient portal account is not linked")
    return patient


async def _care_user_ids(db: AsyncSession, tenant_id: uuid.UUID, patient_id: uuid.UUID) -> set[uuid.UUID]:
    appointment_ids = (await db.scalars(select(Appointment.clinician_id).where(
        Appointment.tenant_id == tenant_id, Appointment.patient_id == patient_id,
        Appointment.clinician_id.is_not(None), Appointment.status.not_in(("cancelled",)),
    ))).all()
    encounter_ids = (await db.scalars(select(Encounter.provider_id).where(
        Encounter.tenant_id == tenant_id, Encounter.patient_id == patient_id,
        Encounter.provider_id.is_not(None),
    ))).all()
    return {item for item in [*appointment_ids, *encounter_ids] if item}


async def _message_recipients(actor: CurrentActor, db: AsyncSession) -> list[dict]:
    patient = await _message_patient(actor, db)
    statement = select(TenantMembership, User).join(User, User.id == TenantMembership.user_id).where(
        TenantMembership.tenant_id == actor.tenant_id, TenantMembership.active.is_(True), User.active.is_(True),
    )
    if patient:
        care_user_ids = await _care_user_ids(db, actor.tenant_id, patient.id)
        if not care_user_ids:
            return []
        statement = statement.where(TenantMembership.user_id.in_(care_user_ids), TenantMembership.role.not_in(("patient", "platform_super_admin")))
    else:
        statement = statement.where(TenantMembership.user_id != actor.user_id, TenantMembership.role.not_in(("patient", "platform_super_admin")))
    rows = (await db.execute(statement.order_by(User.full_name))).all()
    return [{"user_id": str(user.id), "name": user.full_name, "role": membership.role} for membership, user in rows]


async def _message_identity(actor: CurrentActor, db: AsyncSession) -> tuple[uuid.UUID | None, uuid.UUID | None, str]:
    patient = await _message_patient(actor, db)
    if patient:
        return None, patient.id, patient.full_name
    user = await db.get(User, actor.user_id)
    return actor.user_id, None, user.full_name if user else "Team member"


async def _conversation_recipient_user_ids(
    db: AsyncSession, tenant_id: uuid.UUID, participants: list[InternalConversationParticipant],
    sender_user_id: uuid.UUID | None, sender_patient_id: uuid.UUID | None,
) -> set[uuid.UUID]:
    """Resolve participant identities to signed-in users without cross-tenant fanout."""
    recipient_ids = {
        item.user_id for item in participants
        if item.user_id and item.user_id != sender_user_id
    }
    patient_ids = {
        item.patient_id for item in participants
        if item.patient_id and item.patient_id != sender_patient_id
    }
    if patient_ids:
        patient_users = (await db.scalars(
            select(User.id).join(TenantMembership, TenantMembership.user_id == User.id).where(
                TenantMembership.tenant_id == tenant_id, TenantMembership.active.is_(True),
                User.active.is_(True), User.patient_id.in_(patient_ids),
            )
        )).all()
        recipient_ids.update(patient_users)
    return recipient_ids


async def _conversation_for_actor(conversation_id: uuid.UUID, actor: CurrentActor, db: AsyncSession) -> tuple[InternalConversation, list[InternalConversationParticipant], tuple[uuid.UUID | None, uuid.UUID | None, str]]:
    conversation = await db.scalar(select(InternalConversation).where(
        InternalConversation.id == conversation_id, InternalConversation.tenant_id == actor.tenant_id,
    ))
    if not conversation:
        raise HTTPException(404, "conversation not found")
    user_id, patient_id, name = await _message_identity(actor, db)
    participants = (await db.scalars(select(InternalConversationParticipant).where(
        InternalConversationParticipant.conversation_id == conversation.id,
    ))).all()
    if not any((user_id and item.user_id == user_id) or (patient_id and item.patient_id == patient_id) for item in participants):
        raise HTTPException(404, "conversation not found")
    return conversation, participants, (user_id, patient_id, name)


async def _conversation_summaries(actor: CurrentActor, db: AsyncSession) -> dict:
    user_id, patient_id, _ = await _message_identity(actor, db)
    participant_filter = InternalConversationParticipant.user_id == user_id if user_id else InternalConversationParticipant.patient_id == patient_id
    conversation_ids = (await db.scalars(select(InternalConversationParticipant.conversation_id).where(participant_filter))).all()
    if not conversation_ids:
        return {"conversations": [], "unread_count": 0}
    conversations = (await db.scalars(select(InternalConversation).where(
        InternalConversation.id.in_(conversation_ids), InternalConversation.tenant_id == actor.tenant_id,
    ).order_by(InternalConversation.last_message_at.desc().nullslast(), InternalConversation.created_at.desc()))).all()
    ids = [item.id for item in conversations]
    participants = (await db.scalars(select(InternalConversationParticipant).where(InternalConversationParticipant.conversation_id.in_(ids)))).all()
    participant_map: dict[uuid.UUID, list[InternalConversationParticipant]] = {item.id: [] for item in conversations}
    for item in participants:
        participant_map.setdefault(item.conversation_id, []).append(item)
    other_user_ids = {item.user_id for item in participants if item.user_id and item.user_id != user_id}
    other_patient_ids = {item.patient_id for item in participants if item.patient_id and item.patient_id != patient_id}
    users = {item.id: item for item in (await db.scalars(select(User).where(User.id.in_(other_user_ids)))).all()} if other_user_ids else {}
    patients = {item.id: item for item in (await db.scalars(select(Patient).where(Patient.id.in_(other_patient_ids)))).all()} if other_patient_ids else {}
    messages = (await db.scalars(select(InternalMessage).where(InternalMessage.conversation_id.in_(ids), InternalMessage.read_at.is_(None)))).all()
    unread_by_conversation = {item.id: 0 for item in conversations}
    for message in messages:
        is_own = (user_id and message.sender_user_id == user_id) or (patient_id and message.sender_patient_id == patient_id)
        if not is_own:
            unread_by_conversation[message.conversation_id] = unread_by_conversation.get(message.conversation_id, 0) + 1
    records = []
    for conversation in conversations:
        other = next((item for item in participant_map.get(conversation.id, []) if not ((user_id and item.user_id == user_id) or (patient_id and item.patient_id == patient_id))), None)
        name = users[other.user_id].full_name if other and other.user_id in users else patients[other.patient_id].full_name if other and other.patient_id in patients else "Conversation"
        records.append({"id": str(conversation.id), "kind": conversation.kind, "participant_name": name,
                        "last_message_preview": conversation.last_message_preview, "last_message_at": conversation.last_message_at.isoformat() if conversation.last_message_at else None,
                        "unread_count": unread_by_conversation.get(conversation.id, 0)})
    return {"conversations": records, "unread_count": sum(unread_by_conversation.values())}


@router.get("/messages/recipients")
async def list_direct_message_recipients(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    return {"recipients": await _message_recipients(actor, db)}


@router.get("/messages/conversations")
async def list_direct_conversations(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    return await _conversation_summaries(actor, db)


@router.post("/messages/conversations")
async def create_direct_conversation(data: InternalConversationCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    sender_user_id, sender_patient_id, _ = await _message_identity(actor, db)
    if sender_user_id == data.recipient_user_id:
        raise HTTPException(422, "select another person")
    recipient = await db.scalar(select(TenantMembership).where(
        TenantMembership.tenant_id == actor.tenant_id, TenantMembership.user_id == data.recipient_user_id,
        TenantMembership.active.is_(True), TenantMembership.role.not_in(("patient", "platform_super_admin")),
    ))
    if not recipient:
        raise HTTPException(404, "recipient not found")
    if sender_patient_id:
        care_user_ids = await _care_user_ids(db, actor.tenant_id, sender_patient_id)
        if data.recipient_user_id not in care_user_ids:
            raise HTTPException(403, "you can message only assigned care personnel")
    summaries = await _conversation_summaries(actor, db)
    for summary in summaries["conversations"]:
        conversation, participants, _ = await _conversation_for_actor(uuid.UUID(summary["id"]), actor, db)
        if any(item.user_id == data.recipient_user_id for item in participants):
            return {"id": str(conversation.id), "created": False}
    conversation = InternalConversation(tenant_id=actor.tenant_id, kind="patient_care" if sender_patient_id else "staff_direct", created_by_user_id=sender_user_id)
    db.add(conversation)
    await db.flush()
    db.add(InternalConversationParticipant(conversation_id=conversation.id, user_id=data.recipient_user_id))
    db.add(InternalConversationParticipant(conversation_id=conversation.id, user_id=sender_user_id, patient_id=sender_patient_id))
    await db.commit()
    return {"id": str(conversation.id), "created": True}


@router.get("/messages/conversations/{conversation_id}")
async def direct_conversation_messages(conversation_id: uuid.UUID, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    conversation, participants, (user_id, patient_id, _) = await _conversation_for_actor(conversation_id, actor, db)
    rows = (await db.scalars(select(InternalMessage).where(InternalMessage.conversation_id == conversation.id).order_by(InternalMessage.created_at.asc()).limit(300))).all()
    unread = [item for item in rows if not item.read_at and not ((user_id and item.sender_user_id == user_id) or (patient_id and item.sender_patient_id == patient_id))]
    if unread:
        now = datetime.now(timezone.utc)
        for item in unread:
            item.read_at = now
        await db.commit()
    user_ids = {item.sender_user_id for item in rows if item.sender_user_id}
    patient_ids = {item.sender_patient_id for item in rows if item.sender_patient_id}
    users = {item.id: item for item in (await db.scalars(select(User).where(User.id.in_(user_ids)))).all()} if user_ids else {}
    patients = {item.id: item for item in (await db.scalars(select(Patient).where(Patient.id.in_(patient_ids)))).all()} if patient_ids else {}
    return {"id": str(conversation.id), "messages": [{"id": str(item.id), "body": item.body,
            "mine": bool((user_id and item.sender_user_id == user_id) or (patient_id and item.sender_patient_id == patient_id)),
            "sender_name": users[item.sender_user_id].full_name if item.sender_user_id in users else patients[item.sender_patient_id].full_name if item.sender_patient_id in patients else "Team member",
            "created_at": item.created_at.isoformat(), "read_at": item.read_at.isoformat() if item.read_at else None} for item in rows]}


@router.post("/messages/conversations/{conversation_id}/messages")
async def send_direct_message(conversation_id: uuid.UUID, data: InternalMessageCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    conversation, participants, (sender_user_id, sender_patient_id, _) = await _conversation_for_actor(conversation_id, actor, db)
    body = data.body.strip()
    if not body:
        raise HTTPException(422, "message cannot be empty")
    record = InternalMessage(conversation_id=conversation.id, sender_user_id=sender_user_id, sender_patient_id=sender_patient_id, body=body)
    conversation.last_message_at = datetime.now(timezone.utc)
    conversation.last_message_preview = body[:240]
    db.add(record)
    await db.commit()
    from app.services.realtime import publish_user_event
    recipient_ids = await _conversation_recipient_user_ids(
        db, actor.tenant_id, participants, sender_user_id, sender_patient_id,
    )
    for recipient_user_id in recipient_ids:
        await publish_user_event(actor.tenant_id, recipient_user_id, "message", {
            "conversation_id": str(conversation.id), "message_id": str(record.id),
        })
    return {"id": str(record.id), "created_at": record.created_at.isoformat()}


@router.post("/patient-portal/link")
async def link_patient_portal_account(patient_id: uuid.UUID = Body(..., embed=True), actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    patient = await db.scalar(select(Patient).where(Patient.id == patient_id, Patient.tenant_id == actor.tenant_id, Patient.active.is_(True)))
    if not patient:
        raise HTTPException(404, "patient not found")
    user = await db.get(User, actor.user_id)
    if not user:
        raise HTTPException(404, "user not found")
    user.patient_id = patient.id
    await db.commit()
    return {"user_id": str(user.id), "patient_id": str(patient.id), "patient_name": patient.full_name}


@router.post("/patient-portal/accounts")
async def create_patient_portal_account(data: PatientPortalAccountCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    patient = await db.scalar(select(Patient).where(Patient.id == data.patient_id, Patient.tenant_id == actor.tenant_id, Patient.active.is_(True)))
    if not patient:
        raise HTTPException(404, "patient not found")
    email = (data.email or patient.email or "").strip().lower()
    if not email:
        raise HTTPException(422, "patient does not have an email address; add one before creating a portal account")
    user = await db.scalar(select(User).where(User.email == email))
    account_exists = bool(user)
    if user:
        if user.patient_id and user.patient_id != patient.id:
            raise HTTPException(409, "email is already linked to another patient")
        user.patient_id = patient.id
    else:
        # The account cannot be used until its verified owner sets a password
        # through the one-time activation link below.
        user = User(email=email, full_name=patient.full_name,
                    password_hash=hash_password(secrets.token_urlsafe(48)),
                    patient_id=patient.id, password_must_change=True)
        db.add(user)
        await db.flush()
    membership = await db.scalar(select(TenantMembership).where(TenantMembership.tenant_id == actor.tenant_id, TenantMembership.user_id == user.id))
    if membership:
        membership.role = "patient"; membership.active = True
    else:
        db.add(TenantMembership(tenant_id=actor.tenant_id, user_id=user.id, role="patient", branch_ids=[]))
    activation_token = await issue_security_token(db, user, "portal_activation")
    activation_url = f"{settings.patient_portal_activation_url}?token={activation_token}"
    tenant_settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
    communication_settings = (tenant_settings.feature_flags or {}).get("communications", {}) if tenant_settings else {}
    db.add(PatientCommunication(tenant_id=actor.tenant_id, patient_id=patient.id,
        communication_type="patient_portal_activation", channel="email", recipient=email,
        message=_render_communication_template(
            communication_settings, "patient_portal_activation", patient_name=patient.full_name,
            activation_url=activation_url),
        status="queued"))
    await db.commit()
    return {"user_id": str(user.id), "patient_id": str(patient.id), "email": user.email,
            "account_exists": account_exists, "activation_queued": True}


async def _portal_patient(actor: CurrentActor, db: AsyncSession) -> Patient:
    await authorize(db, actor, "patient.portal.access")
    user = await db.get(User, actor.user_id)
    if not user or not user.patient_id:
        raise HTTPException(403, "patient portal account is not linked")
    patient = await db.scalar(select(Patient).where(
        Patient.id == user.patient_id, Patient.tenant_id == actor.tenant_id,
        Patient.active.is_(True),
    ))
    if not patient:
        raise HTTPException(404, "linked patient not found")
    return patient


async def _record_portal_clinical_read(db: AsyncSession, actor: CurrentActor, patient: Patient,
                                       action: str, fields: tuple[str, ...]) -> None:
    """Record a patient's own clinical-data access with a fixed self-service purpose."""
    await record_clinical_access(
        db, actor.tenant_id, patient.id, actor.user_id, action,
        purpose="patient_self_service", fields=fields,
    )
    await db.commit()


def _portal_profile(patient: Patient) -> dict:
    return {
        "id": str(patient.id), "name": patient.full_name, "patient_number": patient.patient_number,
        "date_of_birth": patient.date_of_birth.isoformat() if patient.date_of_birth else None,
        "sex": patient.sex, "phone": patient.phone, "email": patient.email, "address": patient.address,
        "blood_group": patient.blood_group, "preferred_language": patient.preferred_language,
        "emergency_contact_name": patient.emergency_contact_name,
        "emergency_contact_relationship": patient.emergency_contact_relationship,
        "emergency_contact_phone": patient.emergency_contact_phone,
        "email_notifications_enabled": patient.email_notifications_enabled,
        "sms_notifications_enabled": patient.sms_notifications_enabled,
        "privacy_consent_at": patient.portal_privacy_consent_at.isoformat()
        if patient.portal_privacy_consent_at else None,
    }


@router.get("/patient-portal/me")
async def patient_portal_me(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    await _record_portal_clinical_read(
        db, actor, patient, "portal.overview.read",
        ("demographics", "appointments", "laboratory", "radiology", "prescriptions", "billing", "messages", "documents", "wallet"),
    )
    appointments = (await db.scalars(select(Appointment).where(Appointment.tenant_id == actor.tenant_id, Appointment.patient_id == patient.id).order_by(Appointment.scheduled_for.desc()).limit(20))).all()
    labs = (await db.scalars(select(LabOrder).where(LabOrder.tenant_id == actor.tenant_id, LabOrder.patient_id == patient.id).order_by(LabOrder.created_at.desc()).limit(20))).all()
    radiology = (await db.scalars(select(RadiologyOrder).where(RadiologyOrder.tenant_id == actor.tenant_id, RadiologyOrder.patient_id == patient.id).order_by(RadiologyOrder.created_at.desc()).limit(20))).all()
    prescriptions = (await db.scalars(select(Prescription).where(Prescription.tenant_id == actor.tenant_id, Prescription.patient_id == patient.id).order_by(Prescription.created_at.desc()).limit(20))).all()
    invoices = (await db.scalars(select(ClinicalInvoice).where(
        ClinicalInvoice.tenant_id == actor.tenant_id, ClinicalInvoice.patient_id == patient.id,
        ClinicalInvoice.status.not_in(("voided", "cancelled")),
    ).order_by(ClinicalInvoice.created_at.desc()).limit(20))).all()
    total_spent = await db.scalar(select(func.coalesce(func.sum(ClinicalInvoice.paid_amount), Decimal("0"))).where(
        ClinicalInvoice.tenant_id == actor.tenant_id,
        ClinicalInvoice.patient_id == patient.id,
        ClinicalInvoice.status.not_in(("voided", "cancelled")),
    ))
    messages = (await db.scalars(select(PatientCommunication).where(PatientCommunication.tenant_id == actor.tenant_id, PatientCommunication.patient_id == patient.id).order_by(PatientCommunication.created_at.desc()).limit(20))).all()
    documents = (await db.scalars(select(PatientDocument).where(PatientDocument.tenant_id == actor.tenant_id, PatientDocument.patient_id == patient.id).order_by(PatientDocument.created_at.desc()).limit(20))).all()
    wallet, _ = await patient_wallet_snapshot(db, actor.tenant_id, patient.id)
    unread_messages = sum(1 for row in messages if row.sender_type != "patient" and not row.read_at)
    visible_invoices = [item for item in invoices if item.paid_amount > 0 or await clinical_invoice_is_collectible(db, actor.tenant_id, item)]
    return {"patient": _portal_profile(patient), "wallet": {"balance": str(wallet.balance) if wallet else "0", "currency": wallet.currency if wallet else "NGN"}, "total_spent": str(total_spent or Decimal("0")), "unread_messages": unread_messages,
            "appointments": [{"id": str(row.id), "scheduled_for": row.scheduled_for.isoformat(), "status": row.status, "reason": row.reason, "branch_id": str(row.branch_id), "clinician_id": str(row.clinician_id) if row.clinician_id else None, "preferred_clinician_id": str(row.preferred_clinician_id) if row.preferred_clinician_id else None, "duration_minutes": row.duration_minutes} for row in appointments],
            "laboratory": [{"id": str(row.id), "test_name": row.test_name, "status": row.status, "result": row.result if row.status == "reviewed" else None, "result_available": row.status == "reviewed"} for row in labs],
            "radiology": [{"id": str(row.id), "study_name": row.study_name, "status": row.status, "report": row.report if row.approved_at else None, "approved": bool(row.approved_at)} for row in radiology],
            "prescriptions": [{"id": str(row.id), "status": row.status, "notes": row.notes} for row in prescriptions],
            "invoices": [{"id": str(row.id), "description": row.description, "amount": str(row.amount), "paid_amount": str(row.paid_amount), "status": row.status} for row in visible_invoices],
            "messages": [{"id": str(row.id), "thread_id": str(row.thread_id) if row.thread_id else None, "type": row.communication_type, "sender_type": row.sender_type, "channel": row.channel, "message": row.message, "status": row.status, "read_at": row.read_at.isoformat() if row.read_at else None, "created_at": row.created_at.isoformat()} for row in messages],
            "documents": [{"id": str(row.id), "document_type": row.document_type, "title": row.title, "created_at": row.created_at.isoformat()} for row in documents]}


@router.get("/patient-portal/invoices/{invoice_id}")
async def patient_portal_invoice_detail(invoice_id: uuid.UUID,
                                        actor: CurrentActor = Depends(current_actor),
                                        db: AsyncSession = Depends(get_db)):
    """Return a patient-scoped, printable billing document with service context."""
    patient = await _portal_patient(actor, db)
    invoice = await db.scalar(select(ClinicalInvoice).where(
        ClinicalInvoice.id == invoice_id,
        ClinicalInvoice.tenant_id == actor.tenant_id,
        ClinicalInvoice.patient_id == patient.id,
    ))
    if not invoice or (Decimal(str(invoice.paid_amount)) <= 0
                       and not await clinical_invoice_is_collectible(db, actor.tenant_id, invoice)):
        raise HTTPException(404, "invoice not found")

    tenant = await db.get(Tenant, actor.tenant_id)
    appointment = await db.scalar(select(Appointment).where(
        Appointment.tenant_id == actor.tenant_id,
        Appointment.patient_id == patient.id,
        Appointment.consultation_invoice_id == invoice.id,
    ))
    laboratory = await db.scalar(select(LabOrder).where(
        LabOrder.tenant_id == actor.tenant_id,
        LabOrder.patient_id == patient.id,
        LabOrder.invoice_id == invoice.id,
    ))
    radiology = await db.scalar(select(RadiologyOrder).where(
        RadiologyOrder.tenant_id == actor.tenant_id,
        RadiologyOrder.patient_id == patient.id,
        RadiologyOrder.invoice_id == invoice.id,
    ))
    branch = await db.get(Branch, appointment.branch_id) if appointment else None
    clinician_id = ((appointment.clinician_id or appointment.preferred_clinician_id)
                    if appointment else None)
    clinician = await db.scalar(select(Employee).where(
        Employee.tenant_id == actor.tenant_id,
        Employee.user_id == clinician_id,
    )) if clinician_id else None
    service: dict[str, object] = {"type": "clinical", "title": invoice.description}
    booking: dict[str, object] | None = None
    if appointment:
        service = {"type": "consultation", "title": invoice.description}
        booking = {
            "scheduled_for": appointment.scheduled_for.isoformat(),
            "duration_minutes": appointment.duration_minutes,
            "status": appointment.status,
            "reason": appointment.reason,
            "branch_name": branch.name if branch else None,
            "clinician_name": clinician.name if clinician else None,
        }
    elif laboratory:
        service = {
            "type": "laboratory", "title": laboratory.test_name,
            "test_code": laboratory.test_code, "specimen_type": laboratory.specimen_type,
            "priority": laboratory.priority, "status": laboratory.status,
        }
    elif radiology:
        service = {
            "type": "radiology", "title": radiology.study_name,
            "modality": radiology.modality, "priority": radiology.priority,
            "status": radiology.status, "scheduled_for": radiology.scheduled_for.isoformat()
            if radiology.scheduled_for else None,
        }
    await _record_portal_clinical_read(db, actor, patient, "portal.invoice.read", ("billing", "appointments"))
    amount, paid = Decimal(str(invoice.amount)), Decimal(str(invoice.paid_amount))
    return {
        "invoice": {
            "id": str(invoice.id), "number": f"CL-{str(invoice.id).split('-')[0].upper()}",
            "description": invoice.description, "issued_at": invoice.created_at.isoformat(),
            "status": invoice.status, "amount": str(amount), "paid_amount": str(paid),
            "outstanding_amount": str(max(Decimal("0"), amount - paid)),
            "currency": tenant.currency if tenant else "NGN",
        },
        "hospital": {"name": tenant.name if tenant else "Hospital", "branch_name": branch.name if branch else None},
        "patient": {"name": patient.full_name, "patient_number": patient.patient_number},
        "service": service,
        "booking": booking,
    }


@router.get("/patient-portal/profile")
async def patient_portal_profile(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    await _record_portal_clinical_read(db, actor, patient, "portal.profile.read", ("demographics", "contacts", "communication_preferences"))
    return _portal_profile(patient)


@router.patch("/patient-portal/profile")
async def update_patient_portal_profile(data: PatientPortalProfileUpdate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    for field in ("phone", "email", "address", "preferred_language", "emergency_contact_name", "emergency_contact_relationship", "emergency_contact_phone", "email_notifications_enabled", "sms_notifications_enabled"):
        setattr(patient, field, getattr(data, field))
    if data.accept_privacy_terms and not patient.portal_privacy_consent_at:
        patient.portal_privacy_consent_at = datetime.now(timezone.utc)
    await audit(db, actor.tenant_id, "patient_portal.profile_updated", "patient", str(patient.id), {
        "communication_preferences_updated": True,
        "privacy_consent": bool(patient.portal_privacy_consent_at),
    }, str(actor.user_id))
    await db.commit()
    return _portal_profile(patient)


@router.get("/patient-portal/family")
async def patient_portal_family(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    guardian = await _portal_patient(actor, db)
    await _record_portal_clinical_read(db, actor, guardian, "portal.family.read", ("dependent_demographics",))
    rows = (await db.execute(select(PatientPortalDependentAccess, Patient).join(
        Patient, Patient.id == PatientPortalDependentAccess.dependent_patient_id,
    ).where(PatientPortalDependentAccess.tenant_id == actor.tenant_id,
            PatientPortalDependentAccess.guardian_patient_id == guardian.id,
            PatientPortalDependentAccess.status == "active", Patient.active.is_(True)))).all()
    return {"guardian": _portal_profile(guardian), "dependents": [
        {"access_id": str(access.id), "id": str(patient.id), "name": patient.full_name,
         "patient_number": patient.patient_number, "relationship": access.relationship,
         "date_of_birth": patient.date_of_birth.isoformat() if patient.date_of_birth else None}
        for access, patient in rows]}


async def _portal_dependent_patient(dependent_id: uuid.UUID, actor: CurrentActor,
                                    db: AsyncSession) -> tuple[Patient, PatientPortalDependentAccess]:
    """Resolve only an active, hospital-approved caregiver relationship."""
    guardian = await _portal_patient(actor, db)
    row = await db.execute(select(PatientPortalDependentAccess, Patient).join(
        Patient, Patient.id == PatientPortalDependentAccess.dependent_patient_id,
    ).where(
        PatientPortalDependentAccess.tenant_id == actor.tenant_id,
        PatientPortalDependentAccess.guardian_patient_id == guardian.id,
        PatientPortalDependentAccess.dependent_patient_id == dependent_id,
        PatientPortalDependentAccess.status == "active",
        Patient.active.is_(True),
    ))
    result = row.one_or_none()
    if not result:
        raise HTTPException(404, "active dependent portal access not found")
    dependent_access, dependent = result
    await record_clinical_access(
        db, actor.tenant_id, dependent.id, actor.user_id, "portal.proxy_overview.read",
        purpose="patient_proxy_self_service",
        fields=("dependent_demographics", "appointments", "prescriptions", "laboratory", "radiology"),
    )
    await db.commit()
    return dependent, dependent_access


@router.get("/patient-portal/family/{dependent_id}/overview")
async def patient_portal_dependent_overview(dependent_id: uuid.UUID,
                                            actor: CurrentActor = Depends(current_actor),
                                            db: AsyncSession = Depends(get_db)):
    """Narrow proxy view: no billing, messages, document downloads, or portal mutations."""
    patient, access = await _portal_dependent_patient(dependent_id, actor, db)
    appointments = (await db.scalars(select(Appointment).where(
        Appointment.tenant_id == actor.tenant_id, Appointment.patient_id == patient.id,
        Appointment.status.in_(("pending_payment", "booked", "confirmed", "assigned")),
    ).order_by(Appointment.scheduled_for).limit(10))).all()
    prescriptions = (await db.scalars(select(Prescription).where(
        Prescription.tenant_id == actor.tenant_id, Prescription.patient_id == patient.id,
        Prescription.status == "active",
    ).order_by(Prescription.created_at.desc()).limit(20))).all()
    lines = (await db.execute(select(PrescriptionLine, Product).join(
        Product, Product.id == PrescriptionLine.product_id,
    ).join(Prescription, Prescription.id == PrescriptionLine.prescription_id).where(
        Prescription.tenant_id == actor.tenant_id, Prescription.patient_id == patient.id,
        Prescription.status == "active",
    ))).all()
    lines_by_prescription: dict[uuid.UUID, list[dict]] = {}
    for line, product in lines:
        lines_by_prescription.setdefault(line.prescription_id, []).append({
            "product_name": product.name, "dosage": line.dosage, "frequency": line.frequency,
            "duration": line.duration, "instructions": line.instructions,
        })
    laboratories = (await db.scalars(select(LabOrder).where(
        LabOrder.tenant_id == actor.tenant_id, LabOrder.patient_id == patient.id,
        LabOrder.status == "reviewed",
    ).order_by(LabOrder.reviewed_at.desc()).limit(20))).all()
    radiology = (await db.scalars(select(RadiologyOrder).where(
        RadiologyOrder.tenant_id == actor.tenant_id, RadiologyOrder.patient_id == patient.id,
        RadiologyOrder.approved_at.is_not(None),
    ).order_by(RadiologyOrder.approved_at.desc()).limit(20))).all()
    return {
        "dependent": {**_portal_profile(patient), "relationship": access.relationship},
        "appointments": [{"id": str(item.id), "scheduled_for": item.scheduled_for.isoformat(),
                          "status": item.status, "reason": item.reason} for item in appointments],
        "prescriptions": [{"id": str(item.id), "status": item.status, "notes": item.notes,
                           "items": lines_by_prescription.get(item.id, [])} for item in prescriptions],
        "laboratory": [{"test_name": item.test_name, "result": item.result,
                        "reviewed_at": item.reviewed_at.isoformat() if item.reviewed_at else None} for item in laboratories],
        "radiology": [{"study_name": item.study_name, "report": item.report,
                       "approved_at": item.approved_at.isoformat() if item.approved_at else None} for item in radiology],
    }


@router.delete("/patient-portal/family/{dependent_id}", status_code=204)
async def revoke_own_dependent_portal_access(dependent_id: uuid.UUID,
                                             actor: CurrentActor = Depends(current_actor),
                                             db: AsyncSession = Depends(get_db)):
    guardian = await _portal_patient(actor, db)
    access = await db.scalar(select(PatientPortalDependentAccess).where(
        PatientPortalDependentAccess.tenant_id == actor.tenant_id,
        PatientPortalDependentAccess.guardian_patient_id == guardian.id,
        PatientPortalDependentAccess.dependent_patient_id == dependent_id,
        PatientPortalDependentAccess.status == "active",
    ))
    if not access:
        raise HTTPException(404, "active dependent portal access not found")
    access.status = "revoked"
    await audit(db, actor.tenant_id, "patient_portal.dependent_access_revoked_by_guardian",
                "patient_portal_dependent_access", str(access.id), {
                    "guardian_patient_id": str(guardian.id), "dependent_patient_id": str(dependent_id),
                }, str(actor.user_id))
    await db.commit()


@router.post("/patients/dependent-access")
async def grant_dependent_portal_access(data: DependentPortalAccessCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    patients = (await db.scalars(select(Patient).where(Patient.tenant_id == actor.tenant_id,
                                                       Patient.id.in_([data.guardian_patient_id, data.dependent_patient_id]),
                                                       Patient.active.is_(True)))).all()
    if len(patients) != 2 or data.guardian_patient_id == data.dependent_patient_id:
        raise HTTPException(422, "select two different active patients")
    access = await db.scalar(select(PatientPortalDependentAccess).where(
        PatientPortalDependentAccess.tenant_id == actor.tenant_id,
        PatientPortalDependentAccess.guardian_patient_id == data.guardian_patient_id,
        PatientPortalDependentAccess.dependent_patient_id == data.dependent_patient_id,
    ))
    if not access:
        access = PatientPortalDependentAccess(tenant_id=actor.tenant_id, **data.model_dump(), approved_by_user_id=actor.user_id)
        db.add(access)
        await db.flush()
    else:
        access.relationship, access.status, access.approved_by_user_id = data.relationship, "active", actor.user_id
    await audit(db, actor.tenant_id, "patient_portal.dependent_access_granted", "patient_portal_dependent_access", str(access.id), {
        "guardian_patient_id": str(data.guardian_patient_id), "dependent_patient_id": str(data.dependent_patient_id),
        "relationship": data.relationship,
    }, str(actor.user_id))
    await db.commit()
    return {"id": str(access.id), "status": access.status}


@router.delete("/patients/dependent-access/{access_id}", status_code=204)
async def revoke_dependent_portal_access(access_id: uuid.UUID,
                                         actor: CurrentActor = Depends(current_actor),
                                         db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    access = await db.scalar(select(PatientPortalDependentAccess).where(
        PatientPortalDependentAccess.id == access_id,
        PatientPortalDependentAccess.tenant_id == actor.tenant_id,
        PatientPortalDependentAccess.status == "active",
    ))
    if not access:
        raise HTTPException(404, "active dependent portal access not found")
    access.status = "revoked"
    await audit(db, actor.tenant_id, "patient_portal.dependent_access_revoked_by_staff",
                "patient_portal_dependent_access", str(access.id), {
                    "guardian_patient_id": str(access.guardian_patient_id),
                    "dependent_patient_id": str(access.dependent_patient_id),
                }, str(actor.user_id))
    await db.commit()


@router.post("/patient-portal/refill-requests")
async def create_patient_refill_request(data: RefillRequestCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    prescription = await db.scalar(select(Prescription).where(Prescription.id == data.prescription_id,
        Prescription.tenant_id == actor.tenant_id, Prescription.patient_id == patient.id, Prescription.status == "active"))
    if not prescription:
        raise HTTPException(404, "active prescription not found")
    existing = await db.scalar(select(PatientRefillRequest).where(PatientRefillRequest.tenant_id == actor.tenant_id,
        PatientRefillRequest.patient_id == patient.id, PatientRefillRequest.prescription_id == prescription.id,
        PatientRefillRequest.status == "requested"))
    if existing:
        return {"id": str(existing.id), "status": existing.status}
    request = PatientRefillRequest(tenant_id=actor.tenant_id, patient_id=patient.id,
                                   prescription_id=prescription.id, reason=data.reason)
    db.add(request)
    await db.flush()
    await audit(db, actor.tenant_id, "patient_refill.requested", "patient_refill_request", str(request.id), {
        "patient_id": str(patient.id), "prescription_id": str(prescription.id),
    }, str(actor.user_id))
    await db.commit()
    return {"id": str(request.id), "status": request.status}


@router.get("/patient-portal/refill-requests")
async def list_patient_refill_requests(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    await _record_portal_clinical_read(db, actor, patient, "portal.refills.read", ("prescriptions", "refill_requests"))
    rows = (await db.scalars(select(PatientRefillRequest).where(PatientRefillRequest.tenant_id == actor.tenant_id,
        PatientRefillRequest.patient_id == patient.id).order_by(PatientRefillRequest.created_at.desc()))).all()
    return [{"id": str(row.id), "prescription_id": str(row.prescription_id), "reason": row.reason,
             "status": row.status, "review_note": row.review_note, "created_at": row.created_at.isoformat()} for row in rows]


@router.get("/refill-requests")
async def refill_request_worklist(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.prescriptions.read")
    rows = (await db.execute(select(PatientRefillRequest, Patient).join(Patient, Patient.id == PatientRefillRequest.patient_id).where(
        PatientRefillRequest.tenant_id == actor.tenant_id, PatientRefillRequest.status == "requested").order_by(PatientRefillRequest.created_at))).all()
    return [{"id": str(request.id), "patient_id": str(patient.id), "patient_name": patient.full_name,
             "patient_number": patient.patient_number, "prescription_id": str(request.prescription_id),
             "reason": request.reason, "created_at": request.created_at.isoformat()} for request, patient in rows]


@router.patch("/refill-requests/{request_id}")
async def review_refill_request(request_id: uuid.UUID, data: RefillRequestReview, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.prescriptions.create")
    request = await db.scalar(select(PatientRefillRequest).where(PatientRefillRequest.id == request_id,
        PatientRefillRequest.tenant_id == actor.tenant_id, PatientRefillRequest.status == "requested"))
    if not request:
        raise HTTPException(404, "pending refill request not found")
    request.status, request.review_note, request.reviewed_by_user_id = ("approved" if data.approved else "declined"), data.review_note, actor.user_id
    db.add(PatientCommunication(tenant_id=actor.tenant_id, patient_id=request.patient_id,
        communication_type="refill_request", channel="in_app", recipient="patient", sender_type="staff", status="sent",
        sent_at=datetime.now(timezone.utc), message=f"Your refill request was {request.status}. {data.review_note}"))
    await db.commit()
    return {"id": str(request.id), "status": request.status}


@router.get("/patient-portal/care-summary")
async def patient_portal_care_summary(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    await _record_portal_clinical_read(
        db, actor, patient, "portal.care_summary.read",
        ("allergies", "problems", "treatment_plans", "encounters", "prescriptions", "laboratory", "radiology"),
    )
    allergies = (await db.scalars(select(PatientAllergy).where(
        PatientAllergy.tenant_id == actor.tenant_id, PatientAllergy.patient_id == patient.id,
        PatientAllergy.active.is_(True),
    ).order_by(PatientAllergy.created_at.desc()))).all()
    problems = (await db.scalars(select(PatientProblem).where(PatientProblem.tenant_id == actor.tenant_id, PatientProblem.patient_id == patient.id).order_by(PatientProblem.created_at.desc()))).all()
    plans = (await db.scalars(select(TreatmentPlan).where(
        TreatmentPlan.tenant_id == actor.tenant_id, TreatmentPlan.patient_id == patient.id,
        TreatmentPlan.status == "active",
    ).order_by(TreatmentPlan.created_at.desc()).limit(30))).all()
    encounters = (await db.scalars(select(Encounter).where(
        Encounter.tenant_id == actor.tenant_id, Encounter.patient_id == patient.id,
        Encounter.status == "closed",
    ).order_by(Encounter.created_at.desc()).limit(30))).all()
    prescriptions = (await db.scalars(select(Prescription).where(
        Prescription.tenant_id == actor.tenant_id, Prescription.patient_id == patient.id,
        Prescription.status == "active",
    ).order_by(Prescription.created_at.desc()).limit(30))).all()
    lines = (await db.execute(select(PrescriptionLine, Product).join(Product, Product.id == PrescriptionLine.product_id).join(Prescription, Prescription.id == PrescriptionLine.prescription_id).where(
        Prescription.tenant_id == actor.tenant_id, Prescription.patient_id == patient.id,
        Prescription.status == "active",
    ))).all()
    lines_by_prescription: dict[uuid.UUID, list[dict]] = {}
    for line, product in lines:
        lines_by_prescription.setdefault(line.prescription_id, []).append({"product_name": product.name, "dosage": line.dosage, "frequency": line.frequency, "duration": line.duration, "instructions": line.instructions})
    labs = (await db.scalars(select(LabOrder).where(LabOrder.tenant_id == actor.tenant_id, LabOrder.patient_id == patient.id, LabOrder.status == "reviewed").order_by(LabOrder.reviewed_at.desc()).limit(50))).all()
    radiology = (await db.scalars(select(RadiologyOrder).where(RadiologyOrder.tenant_id == actor.tenant_id, RadiologyOrder.patient_id == patient.id, RadiologyOrder.approved_at.is_not(None)).order_by(RadiologyOrder.approved_at.desc()).limit(50))).all()
    return {"allergies": [{"allergen": row.allergen, "reaction": row.reaction, "severity": row.severity} for row in allergies],
            "problems": [{"description": row.description, "status": row.status, "onset_date": row.onset_date.isoformat() if row.onset_date else None} for row in problems],
            "treatment_plans": [{"goals": row.goals, "instructions": row.instructions, "follow_up_date": row.follow_up_date.isoformat() if row.follow_up_date else None} for row in plans],
            "visits": [{"created_at": row.created_at.isoformat(), "status": row.status, "diagnosis": row.diagnosis, "notes": row.notes} for row in encounters],
            "prescriptions": [{"id": str(row.id), "status": row.status, "notes": row.notes, "created_at": row.created_at.isoformat(), "items": lines_by_prescription.get(row.id, [])} for row in prescriptions],
            "laboratory": [{"test_name": row.test_name, "result": row.result, "reviewed_at": row.reviewed_at.isoformat() if row.reviewed_at else None} for row in labs],
            "radiology": [{"study_name": row.study_name, "report": row.report, "approved_at": row.approved_at.isoformat() if row.approved_at else None} for row in radiology]}


@router.get("/patient-portal/goals")
async def patient_portal_goals(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    await _record_portal_clinical_read(db, actor, patient, "portal.goals.read", ("wellness_goals",))
    rows = (await db.scalars(select(PatientWellnessGoal).where(PatientWellnessGoal.tenant_id == actor.tenant_id, PatientWellnessGoal.patient_id == patient.id).order_by(PatientWellnessGoal.created_at.desc()))).all()
    return [{"id": str(row.id), "title": row.title, "target_date": row.target_date.isoformat() if row.target_date else None, "status": row.status} for row in rows]


@router.post("/patient-portal/goals")
async def create_patient_portal_goal(payload: dict = Body(...), actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    title = str(payload.get("title") or "").strip()
    if len(title) < 2 or len(title) > 200: raise HTTPException(422, "goal title must be between 2 and 200 characters")
    target = payload.get("target_date")
    try: target_date = date.fromisoformat(target) if target else None
    except ValueError as error: raise HTTPException(422, "target_date must be a valid date") from error
    goal = PatientWellnessGoal(tenant_id=actor.tenant_id, patient_id=patient.id, title=title, target_date=target_date)
    db.add(goal); await db.commit()
    return {"id": str(goal.id), "title": goal.title, "status": goal.status}


@router.post("/patient-portal/submissions")
async def submit_patient_portal_document(payload: dict = Body(...), actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    title, kind = str(payload.get("title") or "").strip(), str(payload.get("submission_type") or "document")
    if len(title) < 2 or len(title) > 200: raise HTTPException(422, "submission title must be between 2 and 200 characters")
    record = PatientPortalSubmission(tenant_id=actor.tenant_id, patient_id=patient.id, title=title, submission_type=kind, file_url=payload.get("file_url"), consent_text=payload.get("consent_text"))
    db.add(record); await db.commit()
    return {"id": str(record.id), "status": record.status}


@router.post("/appointments/{appointment_id}/telemedicine")
async def create_telemedicine_visit(appointment_id: uuid.UUID, payload: dict = Body(...), actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.appointments.manage")
    appointment = await db.scalar(select(Appointment).where(Appointment.id == appointment_id, Appointment.tenant_id == actor.tenant_id))
    if not appointment: raise HTTPException(404, "appointment not found")
    meeting_url = str(payload.get("meeting_url") or "").strip()
    if not meeting_url.startswith("https://"): raise HTTPException(422, "telemedicine meeting_url must use https")
    visit = await db.scalar(select(PatientTelemedicineVisit).where(PatientTelemedicineVisit.appointment_id == appointment.id))
    if not visit:
        visit = PatientTelemedicineVisit(tenant_id=actor.tenant_id, appointment_id=appointment.id, patient_id=appointment.patient_id, meeting_url=meeting_url, access_code=secrets.token_urlsafe(12))
        db.add(visit)
    else: visit.meeting_url, visit.status = meeting_url, "scheduled"
    db.add(PatientCommunication(tenant_id=actor.tenant_id, patient_id=appointment.patient_id, communication_type="telemedicine", channel="in_app", recipient="patient", sender_type="staff", status="sent", sent_at=datetime.now(timezone.utc), message="Your virtual consultation link is ready in the patient portal."))
    await db.commit(); return {"id": str(visit.id), "status": visit.status}


@router.get("/patient-portal/telemedicine")
async def patient_telemedicine_visits(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    await _record_portal_clinical_read(db, actor, patient, "portal.telemedicine.read", ("appointments", "telemedicine"))
    rows = (await db.execute(select(PatientTelemedicineVisit, Appointment).join(Appointment, Appointment.id == PatientTelemedicineVisit.appointment_id).where(PatientTelemedicineVisit.tenant_id == actor.tenant_id, PatientTelemedicineVisit.patient_id == patient.id, PatientTelemedicineVisit.status == "scheduled").order_by(Appointment.scheduled_for))).all()
    return [{"id": str(visit.id), "scheduled_for": appointment.scheduled_for.isoformat(), "meeting_url": visit.meeting_url, "access_code": visit.access_code} for visit, appointment in rows]


@router.get("/patient-portal/wallet")
async def patient_portal_wallet(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    await _record_portal_clinical_read(db, actor, patient, "portal.wallet.read", ("billing", "wallet"))
    wallet, transactions = await patient_wallet_snapshot(db, actor.tenant_id, patient.id)
    user = await db.get(User, actor.user_id)
    return {"balance": str(wallet.balance) if wallet else "0", "currency": wallet.currency if wallet else "NGN", "active": wallet.active if wallet else True,
            "pin_configured": bool((user.attributes or {}).get("wallet_pin_hash")) if user else False,
            "transactions": [{"id": str(row.id), "amount": str(row.amount), "balance_after": str(row.balance_after), "transaction_type": row.transaction_type, "description": row.description, "invoice_id": str(row.invoice_id) if row.invoice_id else None, "created_at": row.created_at.isoformat()} for row in transactions]}


@router.post("/patient-portal/wallet/invoices/{invoice_id}/pay")
async def patient_wallet_pay_invoice(invoice_id: uuid.UUID, data: PatientWalletInvoicePayment, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    user = await db.get(User, actor.user_id)
    if not user or not verify_password(data.password, user.password_hash):
        raise HTTPException(401, "account password is incorrect")
    pin_hash = (user.attributes or {}).get("wallet_pin_hash")
    if not pin_hash:
        raise HTTPException(409, "set a wallet PIN before making wallet payments")
    if not verify_password(data.pin, pin_hash):
        raise HTTPException(401, "wallet PIN is incorrect")
    try:
        invoice, wallet = await pay_clinical_invoice_from_wallet(
            db, actor.tenant_id, patient_id=patient.id, invoice_id=invoice_id,
            requested_amount=data.amount, user_id=actor.user_id, device_id=str(actor.user_id),
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"invoice_id": str(invoice.id), "invoice_status": invoice.status, "paid_amount": str(invoice.paid_amount), "wallet_balance": str(wallet.balance)}

@router.post("/patient-portal/wallet/pin")
async def set_patient_wallet_pin(data: PatientWalletPinUpdate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "patient.portal.access")
    user = await db.get(User, actor.user_id)
    if not user or not verify_password(data.password, user.password_hash):
        raise HTTPException(401, "account password is incorrect")
    attributes = dict(user.attributes or {}); attributes["wallet_pin_hash"] = hash_password(data.pin); user.attributes = attributes
    await db.commit()
    return {"configured": True}


@router.post("/patients/{patient_id}/wallet/credit")
async def credit_wallet(patient_id: uuid.UUID, data: PatientWalletCredit, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.billing.post")
    try:
        wallet = await credit_patient_wallet(db, actor.tenant_id, patient_id=patient_id,
                                             amount=data.amount, description=data.description,
                                             user_id=actor.user_id, device_id=str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"patient_id": str(patient_id), "balance": str(wallet.balance), "currency": wallet.currency}

@router.post("/patients/{patient_id}/wallet/refund")
async def refund_wallet(patient_id: uuid.UUID, data: PatientWalletRefund, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.billing.post")
    try:
        wallet = await refund_patient_wallet(db, actor.tenant_id, patient_id=patient_id, amount=data.amount,
                                            reason=data.reason, user_id=actor.user_id, device_id=str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"patient_id": str(patient_id), "balance": str(wallet.balance), "currency": wallet.currency}


@router.get("/patient-portal/documents/{document_id}/download")
async def download_patient_document(document_id: uuid.UUID, actor: CurrentActor = Depends(current_actor),
                                    db: AsyncSession = Depends(get_db)):
    """Authorise every patient-document request before handing off to secure storage."""
    await authorize(db, actor, "patient.portal.access")
    user = await db.get(User, actor.user_id)
    document = await db.scalar(select(PatientDocument).where(
        PatientDocument.id == document_id, PatientDocument.tenant_id == actor.tenant_id,
        PatientDocument.patient_id == (user.patient_id if user else None)))
    if not document:
        raise HTTPException(404, "document not found")
    patient = await _portal_patient(actor, db)
    await _record_portal_clinical_read(db, actor, patient, "portal.document.download", ("documents",))
    await audit(db, actor.tenant_id, "patient_document.patient_download", "patient_document",
                str(document.id), {"patient_id": str(document.patient_id)}, str(actor.user_id))
    await db.commit()
    return RedirectResponse(document.file_url, status_code=307, headers={"Cache-Control": "no-store"})


@router.post("/patient-portal/appointments/{appointment_id}/cancel")
async def patient_cancel_appointment(appointment_id: uuid.UUID, payload: dict = Body(default={}), actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    appointment = await db.scalar(select(Appointment).where(Appointment.id == appointment_id, Appointment.tenant_id == actor.tenant_id, Appointment.patient_id == patient.id))
    if not appointment:
        raise HTTPException(404, "appointment not found")
    if appointment.status not in {"pending_payment", "booked", "confirmed", "assigned"}:
        raise HTTPException(400, "only upcoming appointments can be cancelled")
    appointment.status = "cancelled"
    appointment.cancellation_reason = str(payload.get("reason") or "Cancelled by patient")[:2000]
    refund_required = await cancel_appointment_billing(
        db, actor.tenant_id, appointment=appointment, reason=appointment.cancellation_reason,
        actor_id=actor.user_id, device_id=str(actor.user_id),
    )
    await audit(db, actor.tenant_id, "appointment.cancelled_by_patient", "appointment", str(appointment.id), {
        "patient_id": str(patient.id), "reason": appointment.cancellation_reason,
    }, str(actor.user_id))
    await db.commit()
    return {"id": str(appointment.id), "status": appointment.status,
            "refund_required": refund_required}


@router.post("/patient-portal/appointments")
async def patient_book_appointment(payload: dict = Body(...), actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "patient.portal.access")
    user = await db.get(User, actor.user_id)
    if not user or not user.patient_id:
        raise HTTPException(403, "patient portal account is not linked")
    try:
        branch_id = uuid.UUID(str(payload["branch_id"])); clinician_id = uuid.UUID(str(payload["clinician_id"])); scheduled_for = payload["scheduled_for"]
    except (KeyError, ValueError, TypeError) as error:
        raise HTTPException(422, "branch_id, clinician_id, and scheduled_for are required") from error
    data = AppointmentCreate(patient_id=user.patient_id, branch_id=branch_id, clinician_id=clinician_id, scheduled_for=scheduled_for, duration_minutes=int(payload.get("duration_minutes", 30)), reason=str(payload.get("reason") or "Patient appointment"))
    if actor.role != "patient":
        assert_branch_access(actor, data.branch_id)
    try:
        appointment = await create_appointment(db, actor.tenant_id, actor.user_id, data.model_dump(mode="json"), str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return appointment_response(appointment)


@router.post("/patient-portal/appointments/{appointment_id}/reschedule")
async def patient_reschedule_appointment(appointment_id: uuid.UUID, payload: dict = Body(...), actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    appointment = await db.scalar(select(Appointment).where(Appointment.id == appointment_id, Appointment.tenant_id == actor.tenant_id, Appointment.patient_id == patient.id).with_for_update())
    if not appointment:
        raise HTTPException(404, "appointment not found")
    if appointment.status not in {"pending_payment", "booked", "confirmed", "assigned"}:
        raise HTTPException(400, "only upcoming appointments can be rescheduled")
    try:
        scheduled_for = datetime.fromisoformat(str(payload["scheduled_for"]).replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(422, "a valid scheduled_for date and time is required") from error
    if scheduled_for.tzinfo is None:
        scheduled_for = scheduled_for.replace(tzinfo=timezone.utc)
    if scheduled_for <= datetime.now(timezone.utc):
        raise HTTPException(400, "select a future appointment date and time")
    clinician_id = appointment.clinician_id or appointment.preferred_clinician_id
    if clinician_id:
        availability = await clinician_availability(
            db, actor.tenant_id, branch_id=appointment.branch_id, clinician_id=clinician_id,
            scheduled_for=scheduled_for, duration_minutes=appointment.duration_minutes,
            lock=True, exclude_appointment_id=appointment.id,
        )
        if not availability["available"]:
            raise HTTPException(400, str(availability["message"]))
    previous_time = appointment.scheduled_for
    appointment.scheduled_for = scheduled_for
    await audit(db, actor.tenant_id, "appointment.rescheduled_by_patient", "appointment", str(appointment.id), {
        "patient_id": str(patient.id), "previous_scheduled_for": previous_time.isoformat(),
        "scheduled_for": scheduled_for.isoformat(),
    }, str(actor.user_id))
    await db.commit()
    return appointment_response(appointment)


@router.get("/patient-portal/appointments/{appointment_id}/calendar")
async def patient_appointment_calendar(appointment_id: uuid.UUID, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    await _record_portal_clinical_read(db, actor, patient, "portal.appointment.calendar_download", ("appointments",))
    appointment = await db.scalar(select(Appointment).where(Appointment.id == appointment_id,
        Appointment.tenant_id == actor.tenant_id, Appointment.patient_id == patient.id))
    if not appointment:
        raise HTTPException(404, "appointment not found")
    end = appointment.scheduled_for + timedelta(minutes=appointment.duration_minutes)
    stamp = lambda value: value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    title = "Hospital appointment".replace("\\", "\\\\").replace(",", "\\,")
    ics = f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Superstore Health Suite//Patient Portal//EN\r\nBEGIN:VEVENT\r\nUID:{appointment.id}\r\nDTSTAMP:{stamp(datetime.now(timezone.utc))}\r\nDTSTART:{stamp(appointment.scheduled_for)}\r\nDTEND:{stamp(end)}\r\nSUMMARY:{title}\r\nDESCRIPTION:{(appointment.reason or 'Hospital appointment').replace(chr(10), ' ')}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    return Response(ics, media_type="text/calendar", headers={"Content-Disposition": f'attachment; filename="appointment-{appointment.id}.ics"'})


@router.post("/patient-portal/appointments/{appointment_id}/arrive")
async def patient_arrive_for_appointment(appointment_id: uuid.UUID, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    appointment = await db.scalar(select(Appointment).where(Appointment.id == appointment_id,
        Appointment.tenant_id == actor.tenant_id, Appointment.patient_id == patient.id))
    if not appointment or appointment.status not in {"assigned", "booked", "confirmed"}:
        raise HTTPException(400, "this appointment is not ready for arrival check-in")
    now = datetime.now(timezone.utc)
    if abs((appointment.scheduled_for - now).total_seconds()) > 4 * 60 * 60:
        raise HTTPException(400, "arrival check-in is available from four hours before the appointment")
    arrival = await db.scalar(select(PatientArrival).where(PatientArrival.appointment_id == appointment.id))
    if not arrival:
        arrival = PatientArrival(tenant_id=actor.tenant_id, appointment_id=appointment.id, patient_id=patient.id,
                                 arrival_code=secrets.token_urlsafe(18), arrived_at=now)
        db.add(arrival)
        await db.flush()
        await audit(db, actor.tenant_id, "appointment.patient_arrived", "patient_arrival", str(arrival.id), {
            "appointment_id": str(appointment.id), "patient_id": str(patient.id)}, str(actor.user_id))
        await db.commit()
    ahead = await db.scalar(select(func.count(PatientArrival.id)).where(PatientArrival.tenant_id == actor.tenant_id,
        PatientArrival.status == "waiting", PatientArrival.arrived_at < arrival.arrived_at))
    return {"status": arrival.status, "arrival_code": arrival.arrival_code, "queue_ahead": int(ahead or 0),
            "message": "You are in the arrival queue. Please show your code at reception; staff will complete clinical check-in."}


@router.post("/patient-portal/messages")
async def patient_send_message(message: str = Body(..., embed=True), actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    message = message.strip()
    if len(message) < 2 or len(message) > 4000:
        raise HTTPException(422, "message must be between 2 and 4000 characters")
    existing_thread = await db.scalar(select(PatientCommunication.thread_id).where(PatientCommunication.patient_id == patient.id, PatientCommunication.tenant_id == actor.tenant_id, PatientCommunication.thread_id.is_not(None)).order_by(PatientCommunication.created_at.desc()).limit(1))
    thread_id = existing_thread or uuid.uuid4()
    record = PatientCommunication(tenant_id=actor.tenant_id, patient_id=patient.id, communication_type="patient_message", channel="in_app", recipient="hospital", message=message, thread_id=thread_id, sender_type="patient", status="sent", sent_at=datetime.now(timezone.utc), read_at=datetime.now(timezone.utc))
    db.add(record); await db.commit()
    return {"id": str(record.id), "status": record.status}


@router.get("/patient-portal/messages")
async def patient_portal_messages(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    patient = await _portal_patient(actor, db)
    await _record_portal_clinical_read(db, actor, patient, "portal.messages.read", ("care_team_messages",))
    rows = (await db.scalars(select(PatientCommunication).where(
        PatientCommunication.tenant_id == actor.tenant_id,
        PatientCommunication.patient_id == patient.id,
    ).order_by(PatientCommunication.created_at.asc()).limit(200))).all()
    unread = [row for row in rows if row.sender_type != "patient" and row.channel == "in_app" and not row.read_at]
    if unread:
        now = datetime.now(timezone.utc)
        for row in unread:
            row.read_at = now
        await db.commit()
    return {"messages": [{"id": str(row.id), "thread_id": str(row.thread_id) if row.thread_id else None,
                           "type": row.communication_type, "sender_type": row.sender_type,
                           "message": row.message, "status": row.status,
                           "read_at": row.read_at.isoformat() if row.read_at else None,
                           "created_at": row.created_at.isoformat()} for row in rows]}


@router.post("/communications/reply")
async def reply_to_patient_portal_message(data: PatientPortalStaffReply, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    patient = await db.scalar(select(Patient).where(
        Patient.id == data.patient_id, Patient.tenant_id == actor.tenant_id, Patient.active.is_(True),
    ))
    if not patient:
        raise HTTPException(404, "patient not found")
    thread_id = data.thread_id or await db.scalar(select(PatientCommunication.thread_id).where(
        PatientCommunication.tenant_id == actor.tenant_id, PatientCommunication.patient_id == patient.id,
        PatientCommunication.thread_id.is_not(None),
    ).order_by(PatientCommunication.created_at.desc()).limit(1)) or uuid.uuid4()
    record = PatientCommunication(tenant_id=actor.tenant_id, patient_id=patient.id,
                                  communication_type="care_team_reply", channel="in_app",
                                  recipient="patient", message=data.message.strip(), thread_id=thread_id,
                                  sender_type="staff", status="sent", sent_at=datetime.now(timezone.utc))
    db.add(record)
    await audit(db, actor.tenant_id, "patient_communication.replied", "patient_communication", str(record.id), {
        "patient_id": str(patient.id), "thread_id": str(thread_id),
    }, str(actor.user_id))
    await db.commit()
    return {"id": str(record.id), "thread_id": str(thread_id), "status": record.status}


@router.patch("/notifications/{notification_id}/read")
async def mark_internal_notification_read(notification_id: uuid.UUID, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    row = await db.scalar(select(InternalNotification).where(InternalNotification.id == notification_id, InternalNotification.tenant_id == actor.tenant_id, InternalNotification.user_id == actor.user_id))
    if not row:
        raise HTTPException(404, "notification not found")
    from datetime import datetime, timezone
    row.read_at = datetime.now(timezone.utc)
    await db.commit()
    return {"id": str(row.id), "read_at": row.read_at.isoformat()}


@router.get("/communications")
async def list_patient_communications(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.read")
    rows = (await db.execute(select(PatientCommunication, Patient).join(Patient, Patient.id == PatientCommunication.patient_id).where(PatientCommunication.tenant_id == actor.tenant_id).order_by(PatientCommunication.created_at.desc()).limit(200))).all()
    return [{"id": str(row.id), "thread_id": str(row.thread_id) if row.thread_id else None, "patient_id": str(patient.id), "patient_name": patient.full_name, "communication_type": row.communication_type, "sender_type": row.sender_type, "channel": row.channel, "recipient": row.recipient, "message": row.message, "status": row.status, "read_at": row.read_at.isoformat() if row.read_at else None, "retry_count": row.retry_count, "failure_reason": row.failure_reason, "next_attempt_at": row.next_attempt_at.isoformat() if row.next_attempt_at else None, "last_attempt_at": row.last_attempt_at.isoformat() if row.last_attempt_at else None, "provider_message_id": row.provider_message_id, "delivery_status": row.delivery_status, "delivered_at": row.delivered_at.isoformat() if row.delivered_at else None, "provider_event_at": row.provider_event_at.isoformat() if row.provider_event_at else None, "created_at": row.created_at.isoformat()} for row, patient in rows]


@router.patch("/communications/{communication_id}")
async def update_patient_communication(communication_id: uuid.UUID, data: PatientCommunicationStatusUpdate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    record = await db.scalar(select(PatientCommunication).where(PatientCommunication.id == communication_id, PatientCommunication.tenant_id == actor.tenant_id))
    if not record:
        raise HTTPException(404, "communication not found")
    record.status = data.status
    if data.status == "sent":
        from datetime import datetime, timezone
        record.sent_at = datetime.now(timezone.utc)
    await db.commit()
    return {"id": str(record.id), "status": record.status, "sent_at": record.sent_at.isoformat() if record.sent_at else None}


@router.post("/communications/process-queue")
async def process_communication_queue(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    """Process due tenant messages using the same safe worker delivery path."""
    await authorize(db, actor, "hospital.patients.update")
    from app.workers.communications import process_once
    return await process_once(actor.tenant_id)


@router.get("/communications/provider-settings")
async def get_communication_provider_settings(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.read")
    tenant_settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
    value = (tenant_settings.feature_flags or {}).get("communications", {}) if tenant_settings else {}
    from app.services.communication_delivery import configured_provider, provider_availability
    return {
        "provider": value.get("provider", "none"),
        "sms_provider": configured_provider("sms", value),
        "email_provider": configured_provider("email", value),
        "sender_name": value.get("sender_name"), "sender_email": value.get("sender_email"),
        "account_id": value.get("account_id"), "templates": _communication_templates(value),
        "availability": provider_availability(),
    }


@router.get("/billing/hmo-settings")
async def get_hmo_settings(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.billing.approve")
    settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
    return _tenant_hmo_settings(settings).model_dump()


@router.put("/billing/hmo-settings")
async def update_hmo_settings(data: HmoTenantSettings, actor: CurrentActor = Depends(current_actor),
                              db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.billing.approve")
    try:
        saved = await update_hmo_tenant_settings(
            db, actor.tenant_id, data.model_dump(mode="json"), str(actor.user_id))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if edge_mode_enabled():
        # HMO policy is tenant-wide.  The cloud still requires this node's
        # assigned branches so it can validate the node and administrator.
        await enqueue_local_command(
            db, actor.tenant_id, "hospital.hmo_settings.update", actor.user_id,
            sorted(allowed_local_branches()), saved.model_dump(mode="json"))
    await db.commit()
    return saved.model_dump()


PAYMENT_METHOD_PROVIDERS = {"manual_bank_transfer", "in_person", "paystack"}


def _payment_methods(payment: dict) -> list[dict]:
    """Read the multi-method format, transparently upgrading one legacy method."""
    methods = payment.get("methods")
    if isinstance(methods, list):
        return [dict(item) for item in methods if isinstance(item, dict)
                and item.get("provider") in PAYMENT_METHOD_PROVIDERS]
    provider = payment.get("provider", "manual_bank_transfer")
    if provider not in PAYMENT_METHOD_PROVIDERS:
        provider = "manual_bank_transfer"
    return [{
        "id": "default", "name": "Paystack" if provider == "paystack" else
        "Pay at the facility" if provider == "in_person" else "Bank transfer",
        "provider": provider, "active": True, "merchant_name": payment.get("merchant_name"),
        "bank_name": payment.get("bank_name"), "account_number": payment.get("account_number"),
        "payment_note": payment.get("payment_note"), "public_key": payment.get("public_key"),
        "secret_key": payment.get("secret_key"), "webhook_secret": payment.get("webhook_secret"),
    }]


def _public_payment_method(method: dict, *, include_configuration: bool = False) -> dict:
    payload = {
        "id": method["id"], "name": method["name"], "provider": method["provider"],
        "active": bool(method.get("active", True)), "merchant_name": method.get("merchant_name"),
        "bank_name": method.get("bank_name"), "account_number": method.get("account_number"),
        "payment_note": method.get("payment_note"),
    }
    if include_configuration:
        payload.update({"public_key": method.get("public_key"), "secret_key": None,
                        "webhook_secret": None,
                        "secret_configured": bool(method.get("secret_key")),
                        "webhook_secret_configured": bool(method.get("webhook_secret"))})
    return payload


def _configured_payment_method(payment: dict, method_id: str | None, provider: str | None = None) -> dict | None:
    methods = [item for item in _payment_methods(payment) if item.get("active", True)]
    if method_id:
        return next((item for item in methods if item.get("id") == method_id), None)
    if provider:
        return next((item for item in methods if item.get("provider") == provider), None)
    return methods[0] if len(methods) == 1 else None


@router.get("/patient-portal/payment-settings")
async def get_payment_gateway_settings(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.manage")
    settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
    value = (settings.feature_flags or {}).get("payments", {}) if settings else {}
    return {"methods": [_public_payment_method(item, include_configuration=True)
                        for item in _payment_methods(value)], "currency": value.get("currency", "NGN")}


@router.put("/patient-portal/payment-settings")
async def update_payment_gateway_settings(data: PaymentGatewaySettings, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "accounting.manage")
    settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
    if not settings:
        settings = TenantSettings(tenant_id=actor.tenant_id); db.add(settings)
    flags = dict(settings.feature_flags or {})
    previous_methods = {item.get("id"): item for item in _payment_methods(dict(flags.get("payments", {})))}
    if not data.methods or not any(item.active for item in data.methods):
        raise HTTPException(422, "configure at least one active payment method")
    if len({item.id for item in data.methods}) != len(data.methods):
        raise HTTPException(422, "each payment method needs a unique identifier")
    methods: list[dict] = []
    for configured in data.methods:
        item = configured.model_dump()
        prior = previous_methods.get(item["id"], {})
        secret_key, webhook_secret = item.pop("secret_key", None), item.pop("webhook_secret", None)
        if item["provider"] == "manual_bank_transfer":
            if not all(str(item.get(key) or "").strip() for key in ("merchant_name", "bank_name", "account_number")):
                raise HTTPException(422, f"{item['name']} needs an account name, bank name, and account number")
            item.update(public_key=None, secret_key=None, webhook_secret=None)
        elif item["provider"] == "in_person":
            item.update(merchant_name=None, bank_name=None, account_number=None, public_key=None,
                        secret_key=None, webhook_secret=None)
        else:
            item["secret_key"] = encrypt_tenant_secret(secret_key) if secret_key else prior.get("secret_key")
            item["webhook_secret"] = encrypt_tenant_secret(webhook_secret) if webhook_secret else prior.get("webhook_secret")
            if item["active"] and not item.get("secret_key"):
                raise HTTPException(422, f"{item['name']} needs a Paystack secret key before it can be enabled")
        methods.append(item)
    values = {"methods": methods, "currency": data.currency.upper()}
    flags["payments"] = values; settings.feature_flags = flags
    await db.commit()
    return {"methods": [_public_payment_method(item, include_configuration=True) for item in methods],
            "currency": values["currency"]}


@router.get("/patient-portal/payment-instructions")
async def patient_payment_instructions(actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "patient.portal.access")
    settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
    value = (settings.feature_flags or {}).get("payments", {}) if settings else {}
    return {"methods": [_public_payment_method(item) for item in _payment_methods(value)
                        if item.get("active", True)], "currency": value.get("currency", "NGN")}


@router.put("/communications/provider-settings")
async def update_communication_provider_settings(data: CommunicationProviderSettings, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    from app.services.communication_delivery import provider_is_available
    sms_provider, email_provider = data.sms_provider, data.email_provider
    # Preserve compatibility with pre-upgrade clients that send one provider.
    if data.provider:
        if data.provider in {"twilio", "termii"} and sms_provider == "none":
            sms_provider = data.provider
        if data.provider in {"smtp", "sendgrid"} and email_provider == "none":
            email_provider = data.provider
    for provider in (sms_provider, email_provider):
        if provider != "none" and not provider_is_available(provider):
            raise HTTPException(422, f"{provider.title()} is not configured for this deployment; ask the platform operator to configure it")
    tenant_settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
    if not tenant_settings:
        tenant_settings = TenantSettings(tenant_id=actor.tenant_id)
        db.add(tenant_settings)
    flags = dict(tenant_settings.feature_flags or {})
    current = dict(flags.get("communications") or {})
    flags["communications"] = {
        "provider": "none", "sms_provider": sms_provider, "email_provider": email_provider,
        "sender_name": data.sender_name, "sender_email": data.sender_email,
        "account_id": data.account_id,
        "templates": (data.templates.model_dump() if data.templates else _communication_templates(current)),
    }
    tenant_settings.feature_flags = flags
    await db.commit()
    return {**flags["communications"], "availability": {
        "sms": {"twilio": provider_is_available("twilio"), "termii": provider_is_available("termii")},
        "email": {"smtp": provider_is_available("smtp"), "sendgrid": provider_is_available("sendgrid")},
    }}


@router.post("/radiology/orders")
async def order_radiology(data: RadiologyOrderCreate,
                          actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.radiology.order")
    branch_ids: list[str] = []
    if data.encounter_id:
        encounter = await db.get(Encounter, data.encounter_id)
        if not encounter or encounter.tenant_id != actor.tenant_id or not encounter.branch_id:
            raise HTTPException(404, "branch-scoped encounter not found")
        assert_branch_access(actor, encounter.branch_id)
        branch_ids = [str(encounter.branch_id)]
    else:
        raise HTTPException(422, "encounter_id is required for a billable radiology order")
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["radiology_order_id"] = str(uuid.uuid4())
        payload["ordered_by"] = str(actor.user_id)
    try:
        order = await create_radiology_order(
            db, actor.tenant_id, actor.user_id, payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "hospital.radiology_order.create",
                                    actor.user_id, branch_ids, payload)
    await db.commit()
    return {"id": str(order.id), "study_name": order.study_name, "status": order.status,
            "charge_amount": str(order.charge_amount), "invoice_id": str(order.invoice_id)}


@router.get("/radiology/orders")
async def list_radiology_orders(actor: CurrentActor = Depends(current_actor),
                                db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.radiology.order")
    query = select(RadiologyOrder, Patient).join(
        Patient, Patient.id == RadiologyOrder.patient_id).outerjoin(
        Encounter, Encounter.id == RadiologyOrder.encounter_id).where(
            RadiologyOrder.tenant_id == actor.tenant_id)
    if actor.branch_ids:
        query = query.where(Encounter.branch_id.in_(actor.branch_ids))
    rows = (await db.execute(query.order_by(RadiologyOrder.created_at.desc()))).all()
    return [{"id": str(order.id), "patient_id": str(patient.id),
             "patient_name": patient.full_name, "study_name": order.study_name,
             "priority": order.priority, "status": order.status,
             "scheduled_for": order.scheduled_for.isoformat() if order.scheduled_for else None,
             "modality": order.modality, "room": order.room,
             "technician_id": str(order.technician_id) if order.technician_id else None,
             "report": order.report, "charge_amount": str(order.charge_amount),
             "approved_at": order.approved_at.isoformat() if order.approved_at else None,
             "invoice_id": str(order.invoice_id) if order.invoice_id else None} for order, patient in rows]


@router.post("/radiology/orders/{order_id}/report")
async def report(order_id: uuid.UUID, data: RadiologyReportUpdate,
                 actor: CurrentActor = Depends(current_actor),
                 db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.radiology.perform")
    order_record = await db.get(RadiologyOrder, order_id)
    if not order_record or order_record.tenant_id != actor.tenant_id:
        raise HTTPException(404, "radiology order not found")
    branch_ids: list[str] = []
    if order_record.encounter_id:
        encounter = await db.get(Encounter, order_record.encounter_id)
        if not encounter or not encounter.branch_id:
            raise HTTPException(422, "radiology order is not linked to a branch-scoped encounter")
        assert_branch_access(actor, encounter.branch_id)
        branch_ids = [str(encounter.branch_id)]
    elif edge_mode_enabled():
        raise HTTPException(422, "store-local radiology reports require a branch-scoped encounter")
    assert_local_branch_scope(branch_ids)
    try:
        order = await report_radiology(db, actor.tenant_id, actor.user_id, order_id,
                                       data.report, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(
            db, actor.tenant_id, "hospital.radiology_order.report", actor.user_id, branch_ids,
            {"radiology_order_id": str(order_id), "report": data.report})
    await db.commit()
    return {"id": str(order.id), "status": order.status, "report": order.report}


@router.post("/billing/invoices")
async def invoice(data: ClinicalInvoiceCreate, actor: CurrentActor = Depends(current_actor),
                  db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.billing.post")
    try:
        branch_ids = await clinical_invoice_branch_ids(
            db, actor.tenant_id, data.encounter_id, data.admission_id)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    for branch_id in branch_ids:
        assert_branch_access(actor, uuid.UUID(branch_id))
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["clinical_invoice_id"] = str(uuid.uuid4())
        payload["invoice_journal_id"] = str(uuid.uuid4())
    try:
        record = await create_clinical_invoice(db, actor.tenant_id, payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "hospital.clinical_invoice.create",
                                    actor.user_id, branch_ids, payload)
    await db.commit()
    return {"id": str(record.id), "patient_id": str(record.patient_id),
            "amount": str(record.amount), "status": record.status}


@router.post("/billing/invoices/{invoice_id}/void")
async def void_billing_invoice(invoice_id: uuid.UUID, data: InvoiceVoidCreate,
                               actor: CurrentActor = Depends(current_actor),
                               db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.billing.post")
    try:
        record = await void_clinical_invoice(db, actor.tenant_id, invoice_id,
                                             data.reason, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(record.id), "status": record.status}


@router.get("/billing/invoices")
async def list_invoices(actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.billing.read")
    records = (await db.scalars(select(ClinicalInvoice).where(
        ClinicalInvoice.tenant_id == actor.tenant_id).order_by(ClinicalInvoice.created_at.desc()))).all()
    return [{"id": str(item.id), "patient_id": str(item.patient_id),
             "description": item.description, "amount": str(item.amount),
             "paid_amount": str(item.paid_amount), "status": item.status} for item in records]


@router.post("/patient-portal/invoices/{invoice_id}/checkout")
async def start_patient_paystack_checkout(invoice_id: uuid.UUID,
                                          data: PatientPortalCheckout,
                                          actor: CurrentActor = Depends(current_actor),
                                          db: AsyncSession = Depends(get_db)):
    """Start a tenant-owned Paystack checkout for one protected clinical invoice."""
    await authorize(db, actor, "patient.portal.access")
    user = await db.get(User, actor.user_id)
    invoice_record = await db.scalar(select(ClinicalInvoice).where(
        ClinicalInvoice.id == invoice_id, ClinicalInvoice.tenant_id == actor.tenant_id,
        ClinicalInvoice.patient_id == (user.patient_id if user else None),
    ).with_for_update())
    if (not invoice_record or invoice_record.status == "paid"
            or not await clinical_invoice_is_collectible(db, actor.tenant_id, invoice_record)):
        raise HTTPException(404, "invoice is not available for checkout")
    authorization = await db.scalar(select(ServiceAuthorization).where(
        ServiceAuthorization.tenant_id == actor.tenant_id,
        ServiceAuthorization.clinical_invoice_id == invoice_record.id,
    ).with_for_update())
    if not authorization:
        raise HTTPException(422, "invoice is not linked to a protected clinical service")
    settings_record = await db.scalar(select(TenantSettings).where(
        TenantSettings.tenant_id == actor.tenant_id))
    payment = ((settings_record.feature_flags or {}).get("payments", {}) if settings_record else {})
    method = _configured_payment_method(payment, data.payment_method_id, "paystack")
    if not method or method.get("provider") != "paystack":
        raise HTTPException(409, "this tenant has not enabled Paystack for patient payments")
    secret = decrypt_tenant_secret(method.get("secret_key"))
    if not secret:
        raise HTTPException(503, "Paystack is not configured for this tenant")
    outstanding = Decimal(str(invoice_record.amount)) - Decimal(str(invoice_record.paid_amount))
    if outstanding <= 0:
        raise HTTPException(409, "invoice has no outstanding balance")
    currency = str(payment.get("currency", "NGN")).upper()
    if currency != "NGN":
        raise HTTPException(422, "this Paystack checkout currently supports NGN clinical invoices")
    reference = f"cln-{uuid.uuid4().hex}"
    attempt = ClinicalPaymentAttempt(
        tenant_id=actor.tenant_id, service_authorization_id=authorization.id,
        provider=f"paystack:{method['id']}", provider_reference=reference, amount=outstanding,
        currency=currency, status="initialized", submitted_by=actor.user_id,
    )
    db.add(attempt)
    await db.flush()
    body = {
        "email": user.email, "amount": str(int(outstanding * 100)), "currency": currency,
        "reference": reference,
        "callback_url": urlunsplit((
            urlsplit(settings.patient_portal_payment_success_url)._replace(
                query=urlencode(dict(parse_qsl(urlsplit(settings.patient_portal_payment_success_url).query),
                                     reference=reference, invoice_id=str(invoice_record.id)))
            )
        )),
        "metadata": {"clinical_payment_attempt_id": str(attempt.id), "invoice_id": str(invoice_record.id)},
    }
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post("https://api.paystack.co/transaction/initialize", json=body,
                                         headers={"Authorization": f"Bearer {secret}"})
        result = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise HTTPException(502, "could not create the Paystack checkout") from error
    if not response.is_success or not result.get("status") or not result.get("data", {}).get("authorization_url"):
        raise HTTPException(502, "Paystack rejected the clinical checkout")
    await audit(db, actor.tenant_id, "clinical_payment.checkout_started", "clinical_payment_attempt",
                str(attempt.id), {"invoice_id": str(invoice_record.id), "reference": reference,
                                  "amount": str(outstanding), "provider": "paystack",
                                  "payment_method_id": method["id"]}, str(actor.user_id))
    await db.commit()
    return {"reference": reference, "checkout_url": result["data"]["authorization_url"],
            "amount": str(outstanding), "currency": currency}


@router.post("/patient-portal/wallet/checkout")
async def start_patient_wallet_paystack_checkout(data: PatientWalletFundingCheckout,
                                                 actor: CurrentActor = Depends(current_actor),
                                                 db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "patient.portal.access")
    patient = await _portal_patient(actor, db)
    settings_record = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
    payment = ((settings_record.feature_flags or {}).get("payments", {}) if settings_record else {})
    method = _configured_payment_method(payment, None, "paystack")
    if not method:
        raise HTTPException(409, "this tenant has not enabled Paystack for patient payments")
    secret = decrypt_tenant_secret(method.get("secret_key"))
    if not secret:
        raise HTTPException(503, "Paystack is not configured for this tenant")
    currency = str(payment.get("currency", "NGN")).upper()
    if currency != "NGN":
        raise HTTPException(422, "wallet funding currently supports NGN")
    wallet = await db.scalar(select(PatientWallet).where(
        PatientWallet.tenant_id == actor.tenant_id, PatientWallet.patient_id == patient.id).with_for_update())
    if not wallet:
        wallet = PatientWallet(tenant_id=actor.tenant_id, patient_id=patient.id, currency=currency, balance=Decimal("0"))
        db.add(wallet); await db.flush()
    if not wallet.active:
        raise HTTPException(409, "your patient wallet is inactive")
    amount = data.amount
    reference = f"wlt-{uuid.uuid4().hex}"
    attempt = ClinicalPaymentAttempt(tenant_id=actor.tenant_id, service_authorization_id=None,
        wallet_id=wallet.id, purpose="wallet_funding", provider=f"paystack:{method['id']}",
        provider_reference=reference, amount=amount, currency=currency, status="initialized", submitted_by=actor.user_id)
    db.add(attempt); await db.flush()
    callback = urlsplit(settings.patient_portal_payment_success_url)
    callback_url = urlunsplit(callback._replace(query=urlencode(dict(parse_qsl(callback.query), reference=reference, wallet="1"))))
    user = await db.get(User, actor.user_id)
    body = {"email": user.email, "amount": str(int(amount * 100)),
            "currency": currency, "reference": reference, "callback_url": callback_url,
            "metadata": {"clinical_payment_attempt_id": str(attempt.id), "wallet_id": str(wallet.id)}}
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post("https://api.paystack.co/transaction/initialize", json=body,
                                         headers={"Authorization": f"Bearer {secret}"})
        result = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise HTTPException(502, "could not create the Paystack wallet checkout") from error
    if not response.is_success or not result.get("status") or not result.get("data", {}).get("authorization_url"):
        raise HTTPException(502, "Paystack rejected the wallet checkout")
    await db.commit()
    return {"reference": reference, "checkout_url": result["data"]["authorization_url"], "amount": str(amount), "currency": currency}


@router.post("/payment-webhooks/paystack", status_code=200)
async def clinical_paystack_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    """Verify a tenant Paystack callback and release only the matching invoice."""
    raw = await request.body()
    try:
        event = json.loads(raw)
        transaction = event.get("data") or {}
        reference = str(transaction.get("reference") or "")
    except (TypeError, ValueError) as error:
        raise HTTPException(400, "invalid Paystack webhook payload") from error
    attempt = await db.scalar(select(ClinicalPaymentAttempt).where(
        ClinicalPaymentAttempt.provider.like("paystack%"),
        ClinicalPaymentAttempt.provider_reference == reference,
    ).with_for_update())
    if not attempt:
        # A licensing callback belongs to the separate platform billing endpoint.
        return {"received": True}
    settings_record = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == attempt.tenant_id))
    payment = ((settings_record.feature_flags or {}).get("payments", {}) if settings_record else {})
    method_id = attempt.provider.split(":", 1)[1] if ":" in attempt.provider else None
    method = _configured_payment_method(payment, method_id, "paystack")
    # Older attempts were written to a 30-character provider column, which
    # truncated UUID-based payment-method IDs. Resolve those by prefix so a
    # successful payment can still be verified after the schema migration.
    if not method and method_id:
        method = next((item for item in _payment_methods(payment)
                       if item.get("provider") == "paystack"
                       and str(item.get("id", "")).startswith(method_id)), None)
    # Paystack's x-paystack-signature is generated with the transaction
    # secret key. Prefer that key even if an older/custom webhook-secret value
    # was saved in tenant settings; retain the latter only as a compatibility
    # fallback for legacy configurations.
    secret = decrypt_tenant_secret((method or {}).get("secret_key"))
    if not secret:
        secret = decrypt_tenant_secret((method or {}).get("webhook_secret"))
    signature = request.headers.get("x-paystack-signature", "")
    expected = hmac.new((secret or "").encode(), raw, hashlib.sha512).hexdigest()
    if not secret or not hmac.compare_digest(expected, signature):
        raise HTTPException(400, "invalid Paystack webhook signature")
    event_key = f"paystack:{transaction.get('id') or reference}"
    receipt = await db.scalar(select(PaymentWebhookReceipt).where(
        PaymentWebhookReceipt.event_key == event_key).with_for_update())
    if receipt:
        return {"received": True}
    receipt = PaymentWebhookReceipt(tenant_id=attempt.tenant_id, provider=attempt.provider, event_key=event_key,
                                    provider_reference=reference, event_type=str(event.get("event") or ""),
                                    payload=event)
    db.add(receipt)
    if event.get("event") != "charge.success" or transaction.get("status") != "success":
        attempt.status = "failed"; receipt.processing_status = "ignored"
        await db.commit()
        return {"received": True}
    received_amount = Decimal(str(transaction.get("amount", 0))) / Decimal("100")
    if received_amount != attempt.amount or str(transaction.get("currency", "")).upper() != attempt.currency.upper():
        receipt.processing_status = "rejected"
        await db.commit()
        raise HTTPException(400, "Paystack payment amount or currency does not match")
    if attempt.purpose == "wallet_funding" and attempt.wallet_id:
        wallet = await db.scalar(select(PatientWallet).where(
            PatientWallet.id == attempt.wallet_id, PatientWallet.tenant_id == attempt.tenant_id).with_for_update())
        if not wallet:
            raise HTTPException(422, "wallet funding attempt has no wallet")
        if attempt.status != "paid":
            await credit_patient_wallet(db, attempt.tenant_id, patient_id=wallet.patient_id,
                                        amount=attempt.amount, description=f"Paystack wallet funding {reference}",
                                        user_id=attempt.submitted_by, device_id="paystack-webhook")
            attempt.status = "paid"; attempt.paid_at = datetime.now(timezone.utc); attempt.verified_at = attempt.paid_at
            attempt.verification_note = "Paystack signed webhook"
        receipt.processing_status = "processed"; receipt.processed_at = datetime.now(timezone.utc)
        await db.commit()
        return {"received": True}
    authorization = await db.get(ServiceAuthorization, attempt.service_authorization_id)
    if not authorization or not authorization.clinical_invoice_id:
        raise HTTPException(422, "clinical payment attempt has no invoice")
    if attempt.status != "paid":
        await pay_clinical_invoice(db, attempt.tenant_id, authorization.clinical_invoice_id, attempt.amount,
                                   device_id="paystack-webhook", receipt_account_code="1010",
                                   receipt_account_name="Paystack clearing")
        attempt.status = "paid"; attempt.paid_at = datetime.now(timezone.utc)
        attempt.verified_at = attempt.paid_at; attempt.verification_note = "Paystack signed webhook"
        await audit(db, attempt.tenant_id, "clinical_payment.paystack_verified", "clinical_payment_attempt",
                    str(attempt.id), {"reference": reference, "amount": str(attempt.amount)}, "paystack-webhook")
    receipt.processing_status = "processed"; receipt.processed_at = datetime.now(timezone.utc)
    await db.commit()
    return {"received": True}


@router.post("/patient-portal/invoices/{invoice_id}/payment-submissions")
async def patient_submit_invoice_payment(invoice_id: uuid.UUID, data: ManualPaymentSubmission,
                                         actor: CurrentActor = Depends(current_actor),
                                         db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "patient.portal.access")
    user = await db.get(User, actor.user_id)
    invoice_record = await db.scalar(select(ClinicalInvoice).where(ClinicalInvoice.id == invoice_id, ClinicalInvoice.tenant_id == actor.tenant_id, ClinicalInvoice.patient_id == (user.patient_id if user else None)))
    if not invoice_record or not await clinical_invoice_is_collectible(db, actor.tenant_id, invoice_record):
        raise HTTPException(404, "invoice not found")
    settings = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == actor.tenant_id))
    payment = ((settings.feature_flags or {}).get("payments", {}) if settings else {})
    method = _configured_payment_method(payment, data.payment_method_id, "manual_bank_transfer")
    if not method or method.get("provider") != "manual_bank_transfer":
        raise HTTPException(409, "Choose one of this tenant's active bank-transfer payment methods.")
    try:
        record = await submit_transfer(
            db, tenant_id=actor.tenant_id, patient_id=user.patient_id, invoice_id=invoice_id,
            amount=data.amount, bank_reference=data.bank_reference,
            provider=f"transfer:{method['id']}"[:30],
            submitted_by=actor.user_id, proof_url=data.proof_url, device_id=str(actor.user_id),
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(record.id), "status": record.status,
            "bank_reference": record.submitted_reference,
            "message": "Payment submitted for independent billing verification."}


@router.get("/billing/payment-attempts")
async def list_payment_submissions(actor: CurrentActor = Depends(current_actor),
                                   db: AsyncSession = Depends(get_db)):
    """Billing worklist. Never exposes clinical order contents to this flow."""
    await authorize(db, actor, "hospital.billing.post")
    attempts = (await db.scalars(select(ClinicalPaymentAttempt).where(
        ClinicalPaymentAttempt.tenant_id == actor.tenant_id,
        ClinicalPaymentAttempt.status == "submitted",
    ).order_by(ClinicalPaymentAttempt.created_at.asc()))).all()
    result = []
    for attempt in attempts:
        authorization = await db.get(ServiceAuthorization, attempt.service_authorization_id)
        if not authorization:
            continue
        branch_id = await _authorization_branch_id(db, authorization)
        if not branch_id:
            continue
        try:
            assert_branch_access(actor, branch_id)
        except HTTPException:
            continue
        invoice = await db.get(ClinicalInvoice, authorization.clinical_invoice_id) if authorization.clinical_invoice_id else None
        patient = await db.get(Patient, invoice.patient_id) if invoice else None
        result.append({
            "id": str(attempt.id), "amount": str(attempt.amount),
            "provider": attempt.provider, "bank_reference": attempt.submitted_reference,
            "proof_url": attempt.proof_url,
            "submitted_at": attempt.created_at.isoformat(),
            "invoice_id": str(invoice.id) if invoice else None,
            "invoice_description": invoice.description if invoice else "Clinical service",
            "patient_number": patient.patient_number if patient else None,
            "patient_name": patient.full_name if patient else None,
        })
    return {"attempts": result}


@router.post("/billing/payment-attempts/{attempt_id}/verify")
async def verify_payment_submission(attempt_id: uuid.UUID, data: ManualPaymentVerification,
                                    actor: CurrentActor = Depends(current_actor),
                                    db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.billing.post")
    attempt = await db.scalar(select(ClinicalPaymentAttempt).where(
        ClinicalPaymentAttempt.id == attempt_id,
        ClinicalPaymentAttempt.tenant_id == actor.tenant_id,
    ))
    authorization = await db.get(ServiceAuthorization, attempt.service_authorization_id) if attempt else None
    branch_id = await _authorization_branch_id(db, authorization) if authorization else None
    if not attempt or not authorization or not branch_id:
        raise HTTPException(404, "payment submission not found")
    assert_branch_access(actor, branch_id)
    try:
        record = await verify_transfer(
            db, tenant_id=actor.tenant_id, attempt_id=attempt_id, accepted=data.accepted,
            verifier_id=actor.user_id, note=data.verification_note, device_id=str(actor.user_id),
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(record.id), "status": record.status,
            "verified_at": record.verified_at.isoformat() if record.verified_at else None}


@router.post("/billing/invoices/{invoice_id}/pay")
async def pay_billing_invoice(invoice_id: uuid.UUID, data: InvoicePayment,
                              actor: CurrentActor = Depends(current_actor),
                              db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.billing.post")
    invoice_record = await db.get(ClinicalInvoice, invoice_id)
    if not invoice_record or invoice_record.tenant_id != actor.tenant_id:
        raise HTTPException(404, "clinical invoice not found")
    try:
        branch_ids = await clinical_invoice_branch_ids(
            db, actor.tenant_id, invoice_record.encounter_id, invoice_record.admission_id)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    for branch_id in branch_ids:
        assert_branch_access(actor, uuid.UUID(branch_id))
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["payment_journal_id"] = str(uuid.uuid4())
    try:
        record = await pay_clinical_invoice(
            db, actor.tenant_id, invoice_id, data.amount, str(actor.user_id),
            payment_journal_id=payload.get("payment_journal_id"))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        payload["invoice_id"] = str(invoice_id)
        await enqueue_local_command(db, actor.tenant_id, "hospital.clinical_invoice.pay",
                                    actor.user_id, branch_ids, payload)
    await db.commit()
    return {"id": str(record.id), "paid_amount": str(record.paid_amount),
            "status": record.status, "payment_method": data.payment_method}
