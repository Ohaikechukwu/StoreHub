import uuid
from datetime import date, datetime, time
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, JSON, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDAuditMixin


class Ward(UUIDAuditMixin, Base):
    __tablename__ = "wards"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("branches.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    ward_type: Mapped[str] = mapped_column(String(40), default="general")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("tenant_id", "branch_id", "name"),)


class Bed(UUIDAuditMixin, Base):
    __tablename__ = "beds"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    ward_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("wards.id"), index=True)
    bed_number: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="available")
    __table_args__ = (UniqueConstraint("ward_id", "bed_number"),)


class Admission(UUIDAuditMixin, Base):
    __tablename__ = "admissions"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    bed_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("beds.id"), index=True)
    admitted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    admitting_clinician_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    ward_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("wards.id"), nullable=True, index=True)
    admitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    discharged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="admitted")
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    admission_type: Mapped[str] = mapped_column(String(20), default="elective")
    provisional_diagnosis: Mapped[str | None] = mapped_column(Text, nullable=True)
    payment_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    referring_doctor: Mapped[str | None] = mapped_column(String(160), nullable=True)
    expected_length_of_stay_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attendant_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    attendant_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    attendant_relationship: Mapped[str | None] = mapped_column(String(80), nullable=True)
    discharge_notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class NursingNote(UUIDAuditMixin, Base):
    __tablename__ = "nursing_notes"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    admission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("admissions.id"), nullable=True)
    nurse_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    note_type: Mapped[str] = mapped_column(String(40), default="progress")
    content: Mapped[str] = mapped_column(Text)


class ProviderSchedule(UUIDAuditMixin, Base):
    __tablename__ = "provider_schedules"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    clinician_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    branch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("branches.id"), nullable=True)
    weekday: Mapped[int | None] = mapped_column(Integer, nullable=True)
    start_time: Mapped[time | None] = mapped_column(nullable=True)
    end_time: Mapped[time | None] = mapped_column(nullable=True)
    effective_from: Mapped[date | None] = mapped_column(nullable=True)
    effective_to: Mapped[date | None] = mapped_column(nullable=True)
    schedule_type: Mapped[str] = mapped_column(String(20), default="working")
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Appointment(UUIDAuditMixin, Base):
    """A branch-scoped outpatient booking and its hand-off to a clinical encounter."""
    __tablename__ = "appointments"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    branch_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("branches.id"), index=True)
    # A patient may express a preference when booking, but this is not a staff
    # assignment and must not reserve a doctor before financial clearance.
    preferred_clinician_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id"), nullable=True)
    clinician_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("encounters.id"), nullable=True, unique=True)
    booked_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    duration_minutes: Mapped[int] = mapped_column(Integer, default=30)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="booked")
    cancellation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    checked_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consultation_invoice_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("clinical_invoices.id"), nullable=True, unique=True)


class ConsultationFeePolicy(UUIDAuditMixin, Base):
    """Tenant-admin controlled consultation fee, retained as a fee snapshot source."""
    __tablename__ = "consultation_fee_policies"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3), default="NGN")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    configured_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class VitalSign(UUIDAuditMixin, Base):
    __tablename__ = "vital_signs"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("encounters.id"), nullable=True)
    recorded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    temperature_c: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    pulse_bpm: Mapped[int | None] = mapped_column(Integer, nullable=True)
    respiratory_rate: Mapped[int | None] = mapped_column(Integer, nullable=True)
    systolic_bp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    diastolic_bp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    oxygen_saturation: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class PatientAllergy(UUIDAuditMixin, Base):
    __tablename__ = "patient_allergies"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    allergen: Mapped[str] = mapped_column(String(160))
    reaction: Mapped[str | None] = mapped_column(String(240), nullable=True)
    severity: Mapped[str] = mapped_column(String(20), default="unknown")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    recorded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class ConsultationNote(UUIDAuditMixin, Base):
    __tablename__ = "consultation_notes"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("encounters.id"), index=True)
    clinician_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    subjective: Mapped[str | None] = mapped_column(Text, nullable=True)
    objective: Mapped[str | None] = mapped_column(Text, nullable=True)
    assessment: Mapped[str | None] = mapped_column(Text, nullable=True)
    plan: Mapped[str | None] = mapped_column(Text, nullable=True)


class PatientProblem(UUIDAuditMixin, Base):
    __tablename__ = "patient_problems"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("encounters.id"), nullable=True)
    description: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="active")
    onset_date: Mapped[date | None] = mapped_column(nullable=True)
    recorded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class TreatmentPlan(UUIDAuditMixin, Base):
    __tablename__ = "treatment_plans"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("encounters.id"), nullable=True)
    goals: Mapped[str] = mapped_column(Text)
    instructions: Mapped[str] = mapped_column(Text)
    follow_up_date: Mapped[date | None] = mapped_column(nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")
    recorded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class EmergencyVisit(UUIDAuditMixin, Base):
    __tablename__ = "emergency_visits"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("encounters.id"), nullable=True)
    triage_level: Mapped[str] = mapped_column(String(20), default="urgent")
    chief_complaint: Mapped[str] = mapped_column(Text)
    assessment: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="waiting")
    disposition: Mapped[str | None] = mapped_column(String(40), nullable=True)
    recorded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class MedicationAdministration(UUIDAuditMixin, Base):
    __tablename__ = "medication_administrations"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    admission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("admissions.id"), nullable=True)
    prescription_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("prescriptions.id"), nullable=True)
    medication_name: Mapped[str] = mapped_column(String(160))
    dose: Mapped[str] = mapped_column(String(80))
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="scheduled")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    administered_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class TheatreBooking(UUIDAuditMixin, Base):
    __tablename__ = "theatre_bookings"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("encounters.id"), nullable=True)
    procedure: Mapped[str] = mapped_column(String(200))
    theatre_name: Mapped[str] = mapped_column(String(120))
    scheduled_for: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    surgeon_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="scheduled")
    pre_op_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    post_op_notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class MaternityRecord(UUIDAuditMixin, Base):
    __tablename__ = "maternity_records"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    record_type: Mapped[str] = mapped_column(String(20), default="antenatal")
    visit_date: Mapped[date] = mapped_column(nullable=False)
    gestational_weeks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    delivery_method: Mapped[str | None] = mapped_column(String(40), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    recorded_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class NewbornRecord(UUIDAuditMixin, Base):
    __tablename__ = "newborn_records"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    mother_patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    sex: Mapped[str | None] = mapped_column(String(20), nullable=True)
    birth_date: Mapped[date] = mapped_column(nullable=False)
    birth_weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(6, 3), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class PatientCommunication(UUIDAuditMixin, Base):
    __tablename__ = "patient_communications"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    communication_type: Mapped[str] = mapped_column(String(30))
    channel: Mapped[str] = mapped_column(String(20), default="in_app")
    recipient: Mapped[str] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Delivery is performed by a managed worker.  Keeping the retry schedule
    # in the database makes worker restarts safe and avoids busy-looping a
    # provider when it is temporarily unavailable.
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    provider_message_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    delivery_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    provider_event_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    thread_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True, index=True)
    sender_type: Mapped[str] = mapped_column(String(20), default="staff")
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PatientWallet(UUIDAuditMixin, Base):
    """Tenant-scoped prepaid balance for one patient.

    The balance is a convenience projection; every change is retained in the
    immutable wallet transaction ledger below and has an accounting entry.
    """
    __tablename__ = "patient_wallets"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    currency: Mapped[str] = mapped_column(String(3), default="NGN")
    balance: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("tenant_id", "patient_id", name="uq_patient_wallet_tenant_patient"),)


class PatientWalletTransaction(UUIDAuditMixin, Base):
    __tablename__ = "patient_wallet_transactions"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    wallet_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patient_wallets.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    # Positive values credit the patient; negative values pay/refund a balance.
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    balance_after: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    transaction_type: Mapped[str] = mapped_column(String(30))
    description: Mapped[str] = mapped_column(String(240))
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clinical_invoices.id"), nullable=True, index=True)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class PatientPortalDependentAccess(UUIDAuditMixin, Base):
    """Hospital-approved portal access for a guardian or caregiver."""
    __tablename__ = "patient_portal_dependent_access"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    guardian_patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    dependent_patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    relationship: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(20), default="active")
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    __table_args__ = (UniqueConstraint("tenant_id", "guardian_patient_id", "dependent_patient_id", name="uq_portal_dependent_access"),)


class PatientRefillRequest(UUIDAuditMixin, Base):
    __tablename__ = "patient_refill_requests"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    prescription_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("prescriptions.id"), index=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="requested")
    reviewed_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class PatientArrival(UUIDAuditMixin, Base):
    """A patient-declared arrival. Staff still performs formal clinical check-in."""
    __tablename__ = "patient_arrivals"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    appointment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("appointments.id"), unique=True, index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    arrival_code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="waiting")
    arrived_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PatientTelemedicineVisit(UUIDAuditMixin, Base):
    __tablename__ = "patient_telemedicine_visits"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    appointment_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("appointments.id"), unique=True, index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    meeting_url: Mapped[str] = mapped_column(String(1000))
    access_code: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(20), default="scheduled")


class PatientPortalSubmission(UUIDAuditMixin, Base):
    __tablename__ = "patient_portal_submissions"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    submission_type: Mapped[str] = mapped_column(String(40))
    title: Mapped[str] = mapped_column(String(200))
    file_url: Mapped[str | None] = mapped_column(String(600), nullable=True)
    consent_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="submitted")


class PatientWellnessGoal(UUIDAuditMixin, Base):
    __tablename__ = "patient_wellness_goals"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    target_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active")


class InternalNotification(UUIDAuditMixin, Base):
    __tablename__ = "internal_notifications"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    title: Mapped[str] = mapped_column(String(160))
    message: Mapped[str] = mapped_column(Text)
    severity: Mapped[str] = mapped_column(String(20), default="info")
    link: Mapped[str | None] = mapped_column(String(500), nullable=True)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class InternalConversation(UUIDAuditMixin, Base):
    __tablename__ = "internal_conversations"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    kind: Mapped[str] = mapped_column(String(30), default="staff_direct")
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    last_message_preview: Mapped[str | None] = mapped_column(String(240), nullable=True)


class InternalConversationParticipant(UUIDAuditMixin, Base):
    __tablename__ = "internal_conversation_participants"
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("internal_conversations.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    patient_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("patients.id"), nullable=True, index=True)
    __table_args__ = (CheckConstraint("user_id IS NOT NULL OR patient_id IS NOT NULL", name="ck_conversation_participant_identity"),)


class InternalMessage(UUIDAuditMixin, Base):
    __tablename__ = "internal_messages"
    conversation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("internal_conversations.id", ondelete="CASCADE"), index=True)
    sender_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    sender_patient_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("patients.id"), nullable=True, index=True)
    body: Mapped[str] = mapped_column(Text)
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (CheckConstraint("sender_user_id IS NOT NULL OR sender_patient_id IS NOT NULL", name="ck_internal_message_sender"),)


class Referral(UUIDAuditMixin, Base):
    __tablename__ = "referrals"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("encounters.id"), nullable=True)
    referred_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    referred_to: Mapped[str] = mapped_column(String(200))
    reason: Mapped[str] = mapped_column(Text)
    urgency: Mapped[str] = mapped_column(String(20), default="routine")
    status: Mapped[str] = mapped_column(String(20), default="open")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class LabOrder(UUIDAuditMixin, Base):
    __tablename__ = "lab_orders"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("encounters.id"), nullable=True)
    ordered_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    test_catalog_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("diagnostic_tests.id"), nullable=True, index=True)
    test_name: Mapped[str] = mapped_column(String(160))
    test_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    specimen_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    provisional_diagnosis: Mapped[str | None] = mapped_column(Text, nullable=True)
    charge_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    # A laboratory request has one immutable billing document.  Keeping the
    # relation on the order makes retries and accounting traceability explicit.
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clinical_invoices.id"), nullable=True,
                                                          unique=True)
    priority: Mapped[str] = mapped_column(String(20), default="routine")
    status: Mapped[str] = mapped_column(String(30), default="ordered")
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    resulted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    validated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    validated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LabOrderItem(UUIDAuditMixin, Base):
    """An individually actionable test within a laboratory order.

    ``LabOrder`` remains the billable request envelope; individual tests retain
    their own instructions and result lifecycle.  This lets a clinician order a
    panel without creating an artificial all-or-nothing result.
    """
    __tablename__ = "lab_order_items"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    lab_order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("lab_orders.id"), index=True)
    test_catalog_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("diagnostic_tests.id"), nullable=True)
    line_number: Mapped[int] = mapped_column(Integer)
    test_name: Mapped[str] = mapped_column(String(160))
    test_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    specimen_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="ordered")
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    result_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    resulted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    __table_args__ = (UniqueConstraint("lab_order_id", "line_number"),)


class ServiceAuthorization(UUIDAuditMixin, Base):
    """The server-side financial clearance for one clinical service.

    A service is released by payment, verified cover, or a documented emergency
    override.  The service state itself is deliberately independent from this
    authorization so refunds and reconciliation cannot rewrite clinical facts.
    """
    __tablename__ = "service_authorizations"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("encounters.id"), nullable=True, index=True)
    service_type: Mapped[str] = mapped_column(String(40))
    service_id: Mapped[uuid.UUID] = mapped_column(index=True)
    clinical_invoice_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clinical_invoices.id"), nullable=True, unique=True)
    pharmacy_invoice_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("pharmacy_invoices.id"), nullable=True, unique=True)
    status: Mapped[str] = mapped_column(String(30), default="pending")
    authorization_source: Mapped[str | None] = mapped_column(String(30), nullable=True)
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    __table_args__ = (UniqueConstraint("tenant_id", "service_type", "service_id"),)


class HmoServiceCoverage(UUIDAuditMixin, Base):
    """Manual/API verification evidence for one protected clinical service.

    Coverage is intentionally per service and per encounter.  It cannot be
    inferred from a patient merely having an HMO number.
    """
    __tablename__ = "hmo_service_coverages"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    service_authorization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("service_authorizations.id"), unique=True, index=True)
    provider_name: Mapped[str] = mapped_column(String(160))
    hmo_member_id: Mapped[str] = mapped_column(String(120))
    enrollee_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    service_covered: Mapped[bool] = mapped_column(Boolean, default=False)
    pre_auth_required: Mapped[bool] = mapped_column(Boolean, default=False)
    pre_auth_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    patient_copay_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    hmo_covered_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    verification_method: Mapped[str] = mapped_column(String(30), default="manual")
    verified_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class EmergencyCareOverride(UUIDAuditMixin, Base):
    """A financial gate bypass for immediate care, never an unaudited shortcut."""
    __tablename__ = "emergency_care_overrides"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    service_authorization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("service_authorizations.id"), unique=True, index=True)
    invoked_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), index=True)
    reason: Mapped[str] = mapped_column(Text)
    billing_status: Mapped[str] = mapped_column(String(30), default="reconciliation_due")
    reconciled_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reconciliation_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class ClinicalPaymentAttempt(UUIDAuditMixin, Base):
    """A provider payment attempt; the provider reference is the idempotency key."""
    __tablename__ = "clinical_payment_attempts"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    service_authorization_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("service_authorizations.id"), index=True, nullable=True)
    wallet_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("patient_wallets.id"), index=True, nullable=True)
    purpose: Mapped[str] = mapped_column(String(30), default="clinical_invoice")
    provider: Mapped[str] = mapped_column(String(120), default="paystack")
    provider_reference: Mapped[str] = mapped_column(String(160), unique=True, index=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3), default="NGN")
    status: Mapped[str] = mapped_column(String(30), default="initialized")
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    submitted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    # Keep the payer's bank reference separately. provider_reference remains a
    # globally safe idempotency key and must not collide across tenants/banks.
    submitted_reference: Mapped[str | None] = mapped_column(String(160), nullable=True)
    proof_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    verified_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verification_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class PaymentWebhookReceipt(UUIDAuditMixin, Base):
    """Idempotency inbox for verified provider callbacks; sensitive card data is never stored."""
    __tablename__ = "payment_webhook_receipts"
    tenant_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tenants.id"), nullable=True, index=True)
    provider: Mapped[str] = mapped_column(String(120))
    event_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    provider_reference: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    event_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON)
    processing_status: Mapped[str] = mapped_column(String(30), default="received")
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DiagnosticTest(UUIDAuditMixin, Base):
    __tablename__ = "diagnostic_tests"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    code: Mapped[str] = mapped_column(String(60))
    name: Mapped[str] = mapped_column(String(160))
    department: Mapped[str] = mapped_column(String(20), default="laboratory")
    specimen_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    standard_price: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    turnaround_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    result_template: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("tenant_id", "code"),)


class LabSpecimen(UUIDAuditMixin, Base):
    __tablename__ = "lab_specimens"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    lab_order_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("lab_orders.id"), unique=True, index=True)
    accession_number: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    specimen_type: Mapped[str] = mapped_column(String(80), default="blood")
    status: Mapped[str] = mapped_column(String(20), default="pending_collection")
    collected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    collected_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)


class LabQualityControl(UUIDAuditMixin, Base):
    __tablename__ = "lab_quality_controls"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    test_name: Mapped[str] = mapped_column(String(160))
    control_level: Mapped[str] = mapped_column(String(40), default="normal")
    result: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(20), default="passed")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    performed_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))


class RadiologyOrder(UUIDAuditMixin, Base):
    __tablename__ = "radiology_orders"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("encounters.id"), nullable=True)
    ordered_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    study_name: Mapped[str] = mapped_column(String(160))
    charge_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    invoice_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("clinical_invoices.id"), nullable=True,
                                                          unique=True)
    priority: Mapped[str] = mapped_column(String(20), default="routine")
    status: Mapped[str] = mapped_column(String(30), default="ordered")
    report: Mapped[str | None] = mapped_column(Text, nullable=True)
    performed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    scheduled_for: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    modality: Mapped[str | None] = mapped_column(String(60), nullable=True)
    room: Mapped[str | None] = mapped_column(String(80), nullable=True)
    technician_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ClinicalInvoice(UUIDAuditMixin, Base):
    __tablename__ = "clinical_invoices"
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    encounter_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("encounters.id"), nullable=True)
    admission_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("admissions.id"), nullable=True)
    description: Mapped[str] = mapped_column(String(240))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    paid_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    status: Mapped[str] = mapped_column(String(20), default="unpaid")
