import uuid
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field


class PatientCreate(BaseModel):
    # Patients are tenant-wide records, but a store node must declare the
    # physical branch where the registration occurred for edge authorization.
    branch_id: uuid.UUID | None = None
    full_name: str = Field(min_length=2, max_length=200)
    date_of_birth: date
    sex: str = Field(max_length=20)
    phone: str = Field(min_length=3, max_length=40)
    email: str | None = Field(default=None, max_length=200)
    address: str = Field(min_length=2)
    national_id: str | None = Field(default=None, max_length=80)
    referral_source: Literal["walk_in", "referral", "emergency", "corporate", "other"] = "walk_in"
    blood_group: str | None = Field(default=None, max_length=10)
    marital_status: str | None = Field(default=None, max_length=30)
    emergency_contact_name: str | None = Field(default=None, max_length=160)
    emergency_contact_relationship: str | None = Field(default=None, max_length=80)
    emergency_contact_phone: str | None = Field(default=None, max_length=40)
    payment_type: Literal["cash", "insurance", "corporate"] | None = None
    occupation: str | None = Field(default=None, max_length=120)
    religion: str | None = Field(default=None, max_length=80)
    preferred_language: str | None = Field(default=None, max_length=80)
    photo_url: str | None = Field(default=None, max_length=600)


class PatientContactCreate(BaseModel):
    patient_id: uuid.UUID
    name: str = Field(min_length=2, max_length=160)
    relationship: str = Field(min_length=2, max_length=80)
    phone: str = Field(min_length=3, max_length=40)
    email: str | None = Field(default=None, max_length=200)
    is_emergency: bool = True
    is_next_of_kin: bool = False


class PatientInsuranceCreate(BaseModel):
    patient_id: uuid.UUID
    provider: str = Field(min_length=2, max_length=160)
    policy_number: str = Field(min_length=2, max_length=120)
    member_number: str | None = Field(default=None, max_length=120)
    coverage_start: date | None = None
    coverage_end: date | None = None


class PatientDocumentCreate(BaseModel):
    patient_id: uuid.UUID
    title: str = Field(min_length=2, max_length=200)
    document_type: str = Field(default="clinical", max_length=40)
    file_url: str = Field(min_length=5, max_length=600)
    notes: str | None = None


class EncounterCreate(BaseModel):
    patient_id: uuid.UUID
    branch_id: uuid.UUID | None = None
    encounter_type: str = Field(default="outpatient", max_length=40)
    diagnosis: str | None = None
    notes: str | None = None


class PrescriptionLineCreate(BaseModel):
    product_id: uuid.UUID
    quantity: Decimal = Field(gt=0)
    dosage: str = Field(min_length=1, max_length=120)
    frequency: str = Field(min_length=1, max_length=120)
    duration: str | None = Field(default=None, max_length=80)
    instructions: str | None = None


class PrescriptionCreate(BaseModel):
    patient_id: uuid.UUID
    encounter_id: uuid.UUID | None = None
    notes: str | None = None
    lines: list[PrescriptionLineCreate] = Field(min_length=1, max_length=50)


class DispenseCreate(BaseModel):
    prescription_id: uuid.UUID
    branch_id: uuid.UUID
    lines: list["DispenseLineCreate"] = Field(min_length=1, max_length=50)
    notes: str | None = None


class DispenseLineCreate(BaseModel):
    product_id: uuid.UUID
    quantity: Decimal = Field(gt=0)
    batch_number: str | None = Field(default=None, max_length=80)


class InsuranceClaimCreate(BaseModel):
    patient_id: uuid.UUID
    prescription_id: uuid.UUID | None = None
    insurer_name: str = Field(min_length=2, max_length=160)
    member_number: str = Field(min_length=2, max_length=100)
    amount: Decimal = Field(gt=0)
    notes: str | None = None


class InsuranceClaimStatusUpdate(BaseModel):
    status: Literal["submitted", "approved", "rejected", "paid"]
    notes: str | None = None
    approved_amount: Decimal | None = Field(default=None, gt=0)
    settled_amount: Decimal | None = Field(default=None, gt=0)
    remittance_reference: str | None = Field(default=None, min_length=2, max_length=160)


class InsuranceEligibilityUpdate(BaseModel):
    eligibility_status: Literal["pending", "eligible", "ineligible"]
    preauthorization_status: Literal["not_required", "pending", "approved", "denied"] = "not_required"
    authorization_number: str | None = None


class ClaimWriteOffCreate(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    reason: str = Field(min_length=2, max_length=240)


class InvoiceVoidCreate(BaseModel):
    reason: str = Field(min_length=2, max_length=240)


class PrescriptionStatusUpdate(BaseModel):
    status: Literal["active", "cancelled"]
    reason: str = Field(min_length=2, max_length=240)


class PharmacyInvoiceCreate(BaseModel):
    patient_id: uuid.UUID
    prescription_id: uuid.UUID | None = None
    claim_id: uuid.UUID | None = None
    description: str = Field(min_length=2, max_length=240)
    amount: Decimal = Field(gt=0)


class InvoicePayment(BaseModel):
    amount: Decimal = Field(gt=0)
    payment_method: str = Field(default="cash", max_length=30)
