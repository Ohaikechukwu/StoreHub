import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class WardCreate(BaseModel):
    branch_id: uuid.UUID
    name: str = Field(min_length=2, max_length=120)
    ward_type: str = Field(default="general", max_length=40)


class BedCreate(BaseModel):
    ward_id: uuid.UUID
    bed_number: str = Field(min_length=1, max_length=40)


class AdmissionCreate(BaseModel):
    patient_id: uuid.UUID
    admitting_clinician_id: uuid.UUID
    ward_id: uuid.UUID
    bed_id: uuid.UUID
    admission_type: Literal["emergency", "elective", "transfer"]
    provisional_diagnosis: str = Field(min_length=2, max_length=2000)
    reason: str = Field(min_length=2, max_length=2000)
    payment_type: Literal["cash", "insurance", "corporate", "government", "other"]
    admitted_at: datetime | None = None
    referring_doctor: str | None = Field(default=None, max_length=160)
    expected_length_of_stay_days: int | None = Field(default=None, ge=1, le=365)
    attendant_name: str | None = Field(default=None, max_length=160)
    attendant_phone: str | None = Field(default=None, max_length=40)
    attendant_relationship: str | None = Field(default=None, max_length=80)


class DischargeCreate(BaseModel):
    notes: str | None = None


class NursingNoteCreate(BaseModel):
    patient_id: uuid.UUID
    admission_id: uuid.UUID | None = None
    note_type: str = Field(default="progress", max_length=40)
    content: str = Field(min_length=2)


class AppointmentCreate(BaseModel):
    patient_id: uuid.UUID
    branch_id: uuid.UUID
    # Backward-compatible input name for a patient/booking preference.  The
    # actual clinician is selected only after payment, cover, or emergency
    # authorization has released the appointment.
    clinician_id: uuid.UUID | None = None
    preferred_clinician_id: uuid.UUID | None = None
    scheduled_for: datetime
    duration_minutes: int = Field(default=30, ge=5, le=480)
    reason: str | None = Field(default=None, max_length=2000)


class AppointmentStatusUpdate(BaseModel):
    status: Literal["confirmed", "cancelled", "no_show", "completed"]
    cancellation_reason: str | None = Field(default=None, max_length=2000)


class AppointmentAssignmentCreate(BaseModel):
    clinician_id: uuid.UUID


class ConsultationFeePolicyUpdate(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(default="NGN", min_length=3, max_length=3)


class HmoServiceCoverageVerify(BaseModel):
    provider_name: str = Field(min_length=2, max_length=160)
    hmo_member_id: str = Field(min_length=2, max_length=120)
    enrollee_verified: bool
    service_covered: bool
    pre_auth_required: bool = False
    pre_auth_code: str | None = Field(default=None, max_length=120)
    patient_copay_amount: Decimal = Field(default=Decimal("0"), ge=0, max_digits=12, decimal_places=2)
    hmo_covered_amount: Decimal = Field(default=Decimal("0"), ge=0, max_digits=12, decimal_places=2)
    verification_method: Literal["manual", "hmo_portal", "hmo_api", "phone"] = "manual"
    expires_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=2000)


class HmoProviderSettings(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    requires_pre_auth: bool = False
    active: bool = True


class HmoTenantSettings(BaseModel):
    enabled: bool = False
    providers: list[HmoProviderSettings] = Field(default_factory=list, max_length=50)
    verification_methods: list[Literal["manual", "phone", "hmo_portal"]] = Field(
        default_factory=lambda: ["manual", "phone"]
    )


class EmergencyOverrideCreate(BaseModel):
    service_type: Literal["appointment", "lab_order", "prescription"]
    service_id: uuid.UUID
    reason: str = Field(min_length=5, max_length=2000)


class EmergencyOverrideReconcile(BaseModel):
    billing_status: Literal["settled", "written_off", "escalated"]
    reconciliation_note: str = Field(min_length=5, max_length=2000)


class ManualPaymentSubmission(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    bank_reference: str = Field(min_length=4, max_length=160)
    proof_url: str | None = Field(default=None, max_length=500)
    payment_method_id: str | None = Field(default=None, min_length=2, max_length=40)


class ManualPaymentVerification(BaseModel):
    accepted: bool
    verification_note: str = Field(min_length=3, max_length=2000)


class ProviderScheduleCreate(BaseModel):
    clinician_id: uuid.UUID
    branch_id: uuid.UUID | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    start_time: str | None = None
    end_time: str | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    schedule_type: Literal["working", "leave"] = "working"


class VitalSignCreate(BaseModel):
    patient_id: uuid.UUID
    encounter_id: uuid.UUID | None = None
    temperature_c: Decimal | None = Field(default=None, ge=25, le=45)
    pulse_bpm: int | None = Field(default=None, ge=20, le=250)
    respiratory_rate: int | None = Field(default=None, ge=5, le=80)
    systolic_bp: int | None = Field(default=None, ge=40, le=300)
    diastolic_bp: int | None = Field(default=None, ge=20, le=200)
    oxygen_saturation: Decimal | None = Field(default=None, ge=40, le=100)
    weight_kg: Decimal | None = Field(default=None, ge=0, le=500)
    notes: str | None = Field(default=None, max_length=2000)


class AllergyCreate(BaseModel):
    patient_id: uuid.UUID
    allergen: str = Field(min_length=2, max_length=160)
    reaction: str | None = Field(default=None, max_length=240)
    severity: Literal["unknown", "mild", "moderate", "severe"] = "unknown"


class ConsultationNoteCreate(BaseModel):
    patient_id: uuid.UUID
    encounter_id: uuid.UUID
    subjective: str | None = None
    objective: str | None = None
    assessment: str | None = None
    plan: str | None = None


class PatientProblemCreate(BaseModel):
    patient_id: uuid.UUID
    encounter_id: uuid.UUID | None = None
    description: str = Field(min_length=2)
    status: Literal["active", "resolved"] = "active"
    onset_date: date | None = None


class TreatmentPlanCreate(BaseModel):
    patient_id: uuid.UUID
    encounter_id: uuid.UUID | None = None
    goals: str = Field(min_length=2)
    instructions: str = Field(min_length=2)
    follow_up_date: date | None = None


class EmergencyVisitCreate(BaseModel):
    patient_id: uuid.UUID
    encounter_id: uuid.UUID | None = None
    triage_level: Literal["critical", "urgent", "standard", "non_urgent"] = "urgent"
    chief_complaint: str = Field(min_length=2)
    assessment: str | None = None


class EmergencyStatusUpdate(BaseModel):
    status: Literal["waiting", "in_treatment", "discharged", "admitted", "transferred"]
    disposition: str | None = None


class MedicationAdministrationCreate(BaseModel):
    patient_id: uuid.UUID
    admission_id: uuid.UUID | None = None
    prescription_id: uuid.UUID | None = None
    medication_name: str = Field(min_length=2, max_length=160)
    dose: str = Field(min_length=1, max_length=80)
    scheduled_at: datetime
    notes: str | None = None


class MedicationAdministrationStatusUpdate(BaseModel):
    status: Literal["scheduled", "administered", "missed", "held"]
    notes: str | None = None


class TheatreBookingCreate(BaseModel):
    patient_id: uuid.UUID
    encounter_id: uuid.UUID | None = None
    procedure: str = Field(min_length=2, max_length=200)
    theatre_name: str = Field(min_length=2, max_length=120)
    scheduled_for: datetime
    surgeon_id: uuid.UUID | None = None
    pre_op_notes: str | None = None


class TheatreBookingStatusUpdate(BaseModel):
    status: Literal["scheduled", "in_progress", "completed", "cancelled"]
    post_op_notes: str | None = None


class MaternityRecordCreate(BaseModel):
    patient_id: uuid.UUID
    record_type: Literal["antenatal", "delivery", "postnatal"] = "antenatal"
    visit_date: date
    gestational_weeks: int | None = Field(default=None, ge=0, le=45)
    delivery_method: str | None = None
    notes: str | None = None


class NewbornRecordCreate(BaseModel):
    mother_patient_id: uuid.UUID
    name: str | None = None
    sex: str | None = None
    birth_date: date
    birth_weight_kg: Decimal | None = Field(default=None, ge=0, le=20)
    notes: str | None = None


class PatientCommunicationCreate(BaseModel):
    patient_id: uuid.UUID
    communication_type: str = Field(min_length=2, max_length=30)
    channel: Literal["in_app", "sms", "email"] = "in_app"
    recipient: str = Field(min_length=2, max_length=200)
    message: str = Field(min_length=2)

    @model_validator(mode="after")
    def validate_external_recipient(self):
        if "\r" in self.recipient or "\n" in self.recipient:
            raise ValueError("recipient contains an invalid line break")
        if self.channel == "email" and "@" not in self.recipient:
            raise ValueError("email recipient must be a valid email address")
        return self


class PatientCommunicationStatusUpdate(BaseModel):
    status: Literal["queued", "sent", "failed"]


class PatientPortalProfileUpdate(BaseModel):
    phone: str | None = Field(default=None, min_length=3, max_length=40)
    email: str | None = Field(default=None, max_length=200)
    address: str | None = Field(default=None, max_length=2000)
    preferred_language: str | None = Field(default=None, max_length=80)
    emergency_contact_name: str | None = Field(default=None, max_length=160)
    emergency_contact_relationship: str | None = Field(default=None, max_length=80)
    emergency_contact_phone: str | None = Field(default=None, max_length=40)
    email_notifications_enabled: bool = True
    sms_notifications_enabled: bool = True
    accept_privacy_terms: bool = False


class PatientWalletCredit(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    description: str = Field(min_length=2, max_length=240)

class PatientWalletRefund(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    reason: str = Field(min_length=2, max_length=240)

class PatientWalletPinUpdate(BaseModel):
    password: str = Field(min_length=1, max_length=200)
    pin: str = Field(min_length=4, max_length=12)


class PatientWalletInvoicePayment(BaseModel):
    amount: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    password: str = Field(min_length=1, max_length=200)
    pin: str = Field(min_length=4, max_length=12)


class PatientWalletFundingCheckout(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)


class InternalConversationCreate(BaseModel):
    recipient_user_id: uuid.UUID


class InternalMessageCreate(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class PatientPortalStaffReply(BaseModel):
    patient_id: uuid.UUID
    message: str = Field(min_length=2, max_length=4000)
    thread_id: uuid.UUID | None = None


class DependentPortalAccessCreate(BaseModel):
    guardian_patient_id: uuid.UUID
    dependent_patient_id: uuid.UUID
    relationship: str = Field(min_length=2, max_length=80)


class RefillRequestCreate(BaseModel):
    prescription_id: uuid.UUID
    reason: str | None = Field(default=None, max_length=2000)


class RefillRequestReview(BaseModel):
    approved: bool
    review_note: str = Field(min_length=2, max_length=2000)


class CommunicationTemplates(BaseModel):
    """Tenant-owned wording for non-urgent patient communications."""
    appointment_reminder: str = Field(
        default="Hello {patient_name}, your appointment is booked for {scheduled_for}.",
        min_length=2, max_length=2000,
    )
    discharge_reminder: str = Field(
        default="Hello {patient_name}, your hospital discharge has been completed. Please review your discharge instructions.",
        min_length=2, max_length=2000,
    )
    patient_portal_activation: str = Field(
        default="Hello {patient_name}, set up your patient portal using this secure link within 48 hours: {activation_url}",
        min_length=2, max_length=2000,
    )


class CommunicationProviderSettings(BaseModel):
    # ``provider`` is retained for old clients.  New clients configure the
    # independent SMS and email routes below.
    provider: Literal["none", "twilio", "termii", "smtp", "sendgrid"] | None = None
    sms_provider: Literal["none", "twilio", "termii"] = "none"
    email_provider: Literal["none", "smtp", "sendgrid"] = "none"
    sender_name: str | None = Field(default=None, max_length=120)
    sender_email: str | None = Field(default=None, max_length=200)
    account_id: str | None = Field(default=None, max_length=200)
    templates: CommunicationTemplates | None = None

    @model_validator(mode="after")
    def validate_reply_to_email(self):
        if self.sender_email and ("\r" in self.sender_email or "\n" in self.sender_email or "@" not in self.sender_email):
            raise ValueError("sender_email must be a valid email address")
        return self


class PaymentMethodSettings(BaseModel):
    """One patient-facing collection method within a tenant's payment setup."""
    id: str = Field(min_length=2, max_length=40, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=2, max_length=120)
    provider: Literal["manual_bank_transfer", "in_person", "paystack"] = "manual_bank_transfer"
    active: bool = True
    merchant_name: str | None = Field(default=None, max_length=160)
    bank_name: str | None = Field(default=None, max_length=120)
    account_number: str | None = Field(default=None, max_length=40)
    payment_note: str | None = Field(default=None, max_length=500)
    public_key: str | None = Field(default=None, max_length=255)
    secret_key: str | None = Field(default=None, max_length=500)
    webhook_secret: str | None = Field(default=None, max_length=500)


class PaymentGatewaySettings(BaseModel):
    methods: list[PaymentMethodSettings] = Field(default_factory=list, max_length=12)
    currency: str = Field(default="NGN", max_length=3)


class PatientPortalCheckout(BaseModel):
    payment_method_id: str | None = Field(default=None, min_length=2, max_length=40)


class PatientPortalAccountCreate(BaseModel):
    patient_id: uuid.UUID
    email: str | None = Field(default=None, min_length=5, max_length=200)


class ReferralCreate(BaseModel):
    patient_id: uuid.UUID
    encounter_id: uuid.UUID | None = None
    referred_to: str = Field(min_length=2, max_length=200)
    reason: str = Field(min_length=2)
    urgency: Literal["routine", "urgent", "emergency"] = "routine"
    notes: str | None = None


class ReferralStatusUpdate(BaseModel):
    status: Literal["open", "accepted", "completed", "cancelled"]


class LabOrderCreate(BaseModel):
    patient_id: uuid.UUID
    encounter_id: uuid.UUID | None = None
    # Keep the singular field temporarily for offline commands and existing API
    # clients. New clients submit any number of catalog tests in one request.
    test_catalog_id: uuid.UUID | None = None
    test_catalog_ids: list[uuid.UUID] = Field(default_factory=list)
    provisional_diagnosis: str | None = Field(default=None, max_length=2000)
    priority: str = Field(default="routine", max_length=20)

    @model_validator(mode="after")
    def require_at_least_one_test(self):
        if not self.test_catalog_ids and not self.test_catalog_id:
            raise ValueError("select at least one laboratory test")
        return self

    @property
    def selected_test_catalog_ids(self) -> list[uuid.UUID]:
        values = self.test_catalog_ids or ([self.test_catalog_id] if self.test_catalog_id else [])
        return list(dict.fromkeys(values))


class DiagnosticTestCreate(BaseModel):
    code: str = Field(min_length=2, max_length=60)
    name: str = Field(min_length=2, max_length=160)
    specimen_type: str | None = Field(default=None, max_length=80)
    standard_price: Decimal = Field(gt=0)
    turnaround_hours: int | None = Field(default=None, ge=1, le=720)
    result_template: str | None = Field(default=None, max_length=4000)


class LabOrderStatusUpdate(BaseModel):
    status: Literal["sample_collected", "in_progress"]


class LabResultUpdate(BaseModel):
    result: str = Field(min_length=1)


class LabSpecimenCreate(BaseModel):
    lab_order_id: uuid.UUID
    specimen_type: str = Field(default="blood", max_length=80)


class LabSpecimenStatusUpdate(BaseModel):
    status: Literal["pending_collection", "collected", "rejected", "retake_required"]
    rejection_reason: str | None = None


class LabQualityControlCreate(BaseModel):
    test_name: str = Field(min_length=2, max_length=160)
    control_level: str = Field(default="normal", max_length=40)
    result: str = Field(min_length=1, max_length=120)
    status: Literal["passed", "failed"] = "passed"
    notes: str | None = None


class ClinicalStatusUpdate(BaseModel):
    status: str = Field(pattern="^(open|closed)$")
    notes: str | None = None


class RadiologyOrderCreate(BaseModel):
    patient_id: uuid.UUID
    encounter_id: uuid.UUID | None = None
    study_name: str = Field(min_length=2, max_length=160)
    charge_amount: Decimal = Field(gt=0)
    priority: str = Field(default="routine", max_length=20)
    scheduled_for: datetime | None = None
    modality: str | None = Field(default=None, max_length=60)
    room: str | None = Field(default=None, max_length=80)
    technician_id: uuid.UUID | None = None


class RadiologyReportUpdate(BaseModel):
    report: str = Field(min_length=1)


class ClinicalInvoiceCreate(BaseModel):
    patient_id: uuid.UUID
    encounter_id: uuid.UUID | None = None
    admission_id: uuid.UUID | None = None
    description: str = Field(min_length=2, max_length=240)
    amount: Decimal = Field(gt=0)
