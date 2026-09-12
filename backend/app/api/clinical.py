import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.security import CurrentActor, assert_branch_access, current_actor
from app.db.session import get_db
from app.models.catalog import Product
from app.models.clinical import (
    Encounter,
    InsuranceClaim,
    Patient,
    PatientContact,
    PatientDocument,
    PatientInsurance,
    PharmacyInvoice,
    Prescription,
    PrescriptionLine,
)
from app.models.hospital import Admission, LabOrder, NursingNote, RadiologyOrder
from app.models.security import ClinicalAccessEvent
from app.schemas.clinical import (
    ClaimWriteOffCreate,
    DispenseCreate,
    EncounterCreate,
    InsuranceClaimCreate,
    InsuranceClaimStatusUpdate,
    InsuranceEligibilityUpdate,
    InvoicePayment,
    InvoiceVoidCreate,
    PatientContactCreate,
    PatientCreate,
    PatientDocumentCreate,
    PatientInsuranceCreate,
    PharmacyInvoiceCreate,
    PrescriptionCreate,
    PrescriptionStatusUpdate,
)
from app.services.audit import audit
from app.services.clinical import (
    create_encounter,
    create_insurance_claim,
    create_patient,
    create_pharmacy_invoice,
    create_prescription,
    dispense_prescription,
    pay_pharmacy_invoice,
    update_insurance_claim,
    update_prescription_status,
    void_pharmacy_invoice,
    write_off_claim,
)
from app.services.local_replication import (
    assert_local_branch_scope,
    edge_mode_enabled,
    enqueue_local_command,
)
from app.services.privacy import record_clinical_access
from app.services.service_authorization import authorization_for_service

router = APIRouter(prefix="/clinical", tags=["clinical"])


# These roles work from their purpose-built task queues.  Giving them the
# generic patient-record APIs would expose unrelated clinical history and
# would bypass the per-service authorization checks on those queues.
_TASK_QUEUE_ONLY_ROLES = {
    "laboratory_technician",
    "radiology_technician",
    "pharmacist",
    "pharmacy_technician",
}


def _require_general_clinical_record_access(actor: CurrentActor) -> None:
    if actor.role in _TASK_QUEUE_ONLY_ROLES:
        raise HTTPException(
            403,
            "this role may access only its assigned operational task queue",
        )


async def _active_patient_for_actor(db: AsyncSession, actor: CurrentActor,
                                    patient_id: uuid.UUID) -> Patient:
    patient = await db.scalar(select(Patient).where(
        Patient.id == patient_id,
        Patient.tenant_id == actor.tenant_id,
        Patient.active.is_(True),
    ))
    if not patient:
        raise HTTPException(404, "patient not found")
    return patient


async def _record_general_patient_read(db: AsyncSession, actor: CurrentActor,
                                       patient_id: uuid.UUID, purpose: str,
                                       fields: tuple[str, ...]) -> Patient:
    _require_general_clinical_record_access(actor)
    patient = await _active_patient_for_actor(db, actor, patient_id)
    await record_clinical_access(db, actor.tenant_id, patient.id, actor.user_id,
                                 "record.partial_read", purpose, fields)
    return patient


@router.post("/patient-contacts")
async def add_patient_contact(data: PatientContactCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    _require_general_clinical_record_access(actor)
    patient = await _active_patient_for_actor(db, actor, data.patient_id)
    contact = PatientContact(tenant_id=actor.tenant_id, **data.model_dump())
    db.add(contact)
    await db.flush()
    await audit(db, actor.tenant_id, "patient.contact_added", "patient_contact", str(contact.id),
                {"patient_id": str(patient.id), "relationship": contact.relationship}, None)
    await db.commit()
    return {"id": str(contact.id), **{key: getattr(contact, key) for key in ("name", "relationship", "phone", "email", "is_emergency", "is_next_of_kin")}}


@router.get("/patient-contacts/{patient_id}")
async def list_patient_contacts(patient_id: uuid.UUID, purpose: str = Query(min_length=2, max_length=240),
                                actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.read")
    await _record_general_patient_read(db, actor, patient_id, purpose, ("contacts",))
    rows = (await db.scalars(select(PatientContact).where(PatientContact.tenant_id == actor.tenant_id, PatientContact.patient_id == patient_id).order_by(PatientContact.created_at.desc()))).all()
    await db.commit()
    return [{"id": str(row.id), "name": row.name, "relationship": row.relationship, "phone": row.phone, "email": row.email, "is_emergency": row.is_emergency, "is_next_of_kin": row.is_next_of_kin} for row in rows]


@router.post("/patient-documents")
async def add_patient_document(data: PatientDocumentCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    _require_general_clinical_record_access(actor)
    patient = await _active_patient_for_actor(db, actor, data.patient_id)
    record = PatientDocument(tenant_id=actor.tenant_id, uploaded_by=actor.user_id, **data.model_dump())
    db.add(record)
    await db.flush()
    await audit(db, actor.tenant_id, "patient.document_added", "patient_document", str(record.id),
                {"patient_id": str(patient.id), "document_type": record.document_type}, None)
    await db.commit()
    return {"id": str(record.id), "title": record.title, "document_type": record.document_type, "file_url": record.file_url}


@router.get("/patient-documents/{patient_id}")
async def list_patient_documents(patient_id: uuid.UUID, purpose: str = Query(min_length=2, max_length=240),
                                 actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.read")
    await _record_general_patient_read(db, actor, patient_id, purpose, ("documents",))
    rows = (await db.scalars(select(PatientDocument).where(PatientDocument.tenant_id == actor.tenant_id, PatientDocument.patient_id == patient_id).order_by(PatientDocument.created_at.desc()))).all()
    await db.commit()
    return [{"id": str(row.id), "title": row.title, "document_type": row.document_type, "file_url": row.file_url, "notes": row.notes, "created_at": row.created_at.isoformat()} for row in rows]


@router.post("/patient-insurance")
async def add_patient_insurance(data: PatientInsuranceCreate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.update")
    _require_general_clinical_record_access(actor)
    patient = await _active_patient_for_actor(db, actor, data.patient_id)
    record = PatientInsurance(tenant_id=actor.tenant_id, **data.model_dump())
    db.add(record)
    await db.flush()
    await audit(db, actor.tenant_id, "patient.insurance_added", "patient_insurance", str(record.id),
                {"patient_id": str(patient.id), "provider": record.provider}, None)
    await db.commit()
    return {"id": str(record.id), "provider": record.provider, "policy_number": record.policy_number, "active": record.active}


@router.get("/patient-insurance/{patient_id}")
async def list_patient_insurance(patient_id: uuid.UUID, purpose: str = Query(min_length=2, max_length=240),
                                 actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.read")
    await _record_general_patient_read(db, actor, patient_id, purpose, ("insurance",))
    rows = (await db.scalars(select(PatientInsurance).where(PatientInsurance.tenant_id == actor.tenant_id, PatientInsurance.patient_id == patient_id).order_by(PatientInsurance.created_at.desc()))).all()
    await db.commit()
    return [{"id": str(row.id), "provider": row.provider, "policy_number": row.policy_number, "member_number": row.member_number, "coverage_start": row.coverage_start.isoformat() if row.coverage_start else None, "coverage_end": row.coverage_end.isoformat() if row.coverage_end else None, "active": row.active} for row in rows]


@router.post("/patients")
async def add_patient(data: PatientCreate, actor: CurrentActor = Depends(current_actor),
                     db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.create")
    payload = data.model_dump(mode="json")
    branch_ids = [str(data.branch_id)] if data.branch_id else []
    if edge_mode_enabled() and not branch_ids:
        raise HTTPException(422, "branch_id is required when registering a patient on a store node")
    assert_local_branch_scope(branch_ids)
    if edge_mode_enabled():
        payload["patient_id"] = str(uuid.uuid4())
    try:
        patient = await create_patient(db, actor.tenant_id, payload, str(actor.user_id))
    except ValueError as error:
        if str(error).startswith("possible duplicate patient"):
            raise HTTPException(409, str(error)) from error
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        payload["patient_number"] = patient.patient_number
        await enqueue_local_command(db, actor.tenant_id, "clinical.patient.create", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return {"id": str(patient.id), "patient_number": patient.patient_number,
            "full_name": patient.full_name}


@router.get("/patients")
async def list_patients(actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.read")
    patients = (await db.scalars(select(Patient).where(
        Patient.tenant_id == actor.tenant_id, Patient.active.is_(True)).order_by(Patient.full_name))).all()
    if actor.role in _TASK_QUEUE_ONLY_ROLES:
        return [{"id": str(item.id), "patient_number": item.patient_number,
                 "full_name": item.full_name} for item in patients]
    return [{"id": str(item.id), "patient_number": item.patient_number,
             "full_name": item.full_name, "date_of_birth": item.date_of_birth.isoformat()
             if item.date_of_birth else None, "phone": item.phone, "email": item.email,
             "national_id": item.national_id, "referral_source": item.referral_source,
             "blood_group": item.blood_group, "marital_status": item.marital_status} for item in patients]


@router.get("/patients/{patient_id}/record")
async def patient_record(patient_id: uuid.UUID, purpose: str = Query(min_length=2, max_length=240),
                         actor: CurrentActor = Depends(current_actor),
                         db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.patients.read")
    _require_general_clinical_record_access(actor)
    patient = await db.scalar(select(Patient).where(
        Patient.id == patient_id, Patient.tenant_id == actor.tenant_id))
    if not patient:
        raise HTTPException(404, "patient not found")
    await record_clinical_access(db, actor.tenant_id, patient.id, actor.user_id,
                                 "record.read", purpose,
                                 ("demographics", "encounters", "admissions", "prescriptions",
                                  "laboratory", "radiology", "nursing"))
    encounters = (await db.scalars(select(Encounter).where(
        Encounter.patient_id == patient.id, Encounter.tenant_id == actor.tenant_id))).all()
    admissions = (await db.scalars(select(Admission).where(
        Admission.patient_id == patient.id, Admission.tenant_id == actor.tenant_id))).all()
    prescriptions = (await db.scalars(select(Prescription).where(
        Prescription.patient_id == patient.id, Prescription.tenant_id == actor.tenant_id))).all()
    labs = (await db.scalars(select(LabOrder).where(
        LabOrder.patient_id == patient.id, LabOrder.tenant_id == actor.tenant_id))).all()
    radiology = (await db.scalars(select(RadiologyOrder).where(
        RadiologyOrder.patient_id == patient.id, RadiologyOrder.tenant_id == actor.tenant_id))).all()
    notes = (await db.scalars(select(NursingNote).where(
        NursingNote.patient_id == patient.id, NursingNote.tenant_id == actor.tenant_id))).all()
    await db.commit()
    return {"patient": {"id": str(patient.id), "patient_number": patient.patient_number,
                         "full_name": patient.full_name, "date_of_birth":
                         patient.date_of_birth.isoformat() if patient.date_of_birth else None,
                         "sex": patient.sex, "phone": patient.phone, "email": patient.email},
            "encounters": [{"id": str(item.id), "status": item.status,
                            "diagnosis": item.diagnosis} for item in encounters],
            "admissions": [{"id": str(item.id), "bed_id": str(item.bed_id),
                            "status": item.status} for item in admissions],
            "prescriptions": [{"id": str(item.id), "status": item.status}
                              for item in prescriptions],
            "laboratory": [{"id": str(item.id), "test_name": item.test_name,
                            "status": item.status, "result": item.result} for item in labs],
            "radiology": [{"id": str(item.id), "study_name": item.study_name,
                           "status": item.status, "report": item.report} for item in radiology],
                         "nursing": [{"id": str(item.id), "note_type": item.note_type,
                         "content": item.content} for item in notes]}


@router.get("/access-events")
async def list_clinical_access_events(actor: CurrentActor = Depends(current_actor),
                                      db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "audit.read")
    events = (await db.scalars(select(ClinicalAccessEvent).where(
        ClinicalAccessEvent.tenant_id == actor.tenant_id).order_by(
            ClinicalAccessEvent.created_at.desc()).limit(500))).all()
    return [{"id": str(event.id), "patient_id": str(event.patient_id),
             "actor_id": str(event.actor_id), "action": event.action,
             "purpose": event.purpose, "fields_accessed": event.fields_accessed,
             "created_at": event.created_at.isoformat()} for event in events]


@router.post("/encounters")
async def add_encounter(data: EncounterCreate, actor: CurrentActor = Depends(current_actor),
                        db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "hospital.encounters.manage", request=data.model_dump(mode="json"))
    if data.branch_id:
        assert_branch_access(actor, data.branch_id)
    branch_ids = [str(data.branch_id)] if data.branch_id else []
    if edge_mode_enabled() and not branch_ids:
        raise HTTPException(422, "branch_id is required for a store-local encounter")
    assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["encounter_id"] = str(uuid.uuid4())
        payload["provider_id"] = str(actor.user_id)
    try:
        encounter = await create_encounter(db, actor.tenant_id, actor.user_id,
                                           payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(404, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "clinical.encounter.create", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return {"id": str(encounter.id), "patient_id": str(encounter.patient_id),
            "status": encounter.status}


@router.post("/prescriptions")
async def add_prescription(data: PrescriptionCreate, actor: CurrentActor = Depends(current_actor),
                           db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.prescriptions.create")
    payload = data.model_dump(mode="json")
    branch_ids: list[str] = []
    if edge_mode_enabled():
        if not data.encounter_id:
            raise HTTPException(422, "encounter_id is required for a store-local prescription")
        encounter = await db.get(Encounter, data.encounter_id)
        if not encounter or encounter.tenant_id != actor.tenant_id or not encounter.branch_id:
            raise HTTPException(422, "prescription encounter must belong to an assigned branch")
        assert_branch_access(actor, encounter.branch_id)
        branch_ids = [str(encounter.branch_id)]
        assert_local_branch_scope(branch_ids)
        payload["prescription_id"] = str(uuid.uuid4())
        payload["prescriber_id"] = str(actor.user_id)
        for line in payload["lines"]:
            line["prescription_line_id"] = str(uuid.uuid4())
    try:
        prescription = await create_prescription(db, actor.tenant_id, actor.user_id,
                                                 payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "clinical.prescription.create", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return {"id": str(prescription.id), "patient_id": str(prescription.patient_id),
            "status": prescription.status}


@router.get("/prescriptions")
async def list_prescriptions(actor: CurrentActor = Depends(current_actor),
                             db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.prescriptions.read")
    query = select(Prescription, Patient).join(
        Patient, Patient.id == Prescription.patient_id).outerjoin(
        Encounter, Encounter.id == Prescription.encounter_id).where(
            Prescription.tenant_id == actor.tenant_id,
            Patient.tenant_id == actor.tenant_id)
    if actor.branch_ids:
        query = query.where(Encounter.branch_id.in_(actor.branch_ids))
    rows = (await db.execute(query.order_by(Prescription.created_at.desc()))).all()
    items = []
    for prescription, patient in rows:
        authorization = await authorization_for_service(
            db, actor.tenant_id, "prescription", prescription.id)
        released = bool(authorization and authorization.status in {"authorized", "emergency_authorized"})
        may_read_locked = prescription.prescriber_id == actor.user_id or actor.role in {
            "owner", "admin", "hospital_administrator",
        } or actor.is_platform_administrator
        if not released and not may_read_locked:
            items.append({
                "id": str(prescription.id), "patient_id": str(patient.id),
                "patient_number": patient.patient_number, "status": "awaiting_clearance",
                "authorization_status": authorization.status if authorization else "pending",
                "locked": True, "created_at": prescription.created_at.isoformat(),
            })
            continue
        lines = (await db.scalars(select(PrescriptionLine).where(
            PrescriptionLine.prescription_id == prescription.id))).all()
        products = (await db.scalars(select(Product).where(
            Product.id.in_([line.product_id for line in lines]),
            Product.tenant_id == actor.tenant_id))).all() if lines else []
        product_by_id = {product.id: product for product in products}
        items.append({
            "id": str(prescription.id),
            "patient_id": str(patient.id),
            "patient_number": patient.patient_number,
            "patient_name": patient.full_name,
            "status": prescription.status,
            "authorization_status": authorization.status if authorization else "pending",
            "locked": not released,
            "notes": prescription.notes,
            "created_at": prescription.created_at.isoformat(),
            "lines": [{
                "id": str(line.id),
                "product_id": str(line.product_id),
                "product_name": product_by_id[line.product_id].name
                if line.product_id in product_by_id else "Unknown product",
                "quantity": str(line.quantity),
                "dosage": line.dosage,
                "frequency": line.frequency,
                "duration": line.duration,
                "instructions": line.instructions,
                "controlled": product_by_id[line.product_id].controlled
                if line.product_id in product_by_id else False,
            } for line in lines],
        })
    return items


@router.post("/dispenses")
async def dispense(data: DispenseCreate, actor: CurrentActor = Depends(current_actor),
                   db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.dispense", request=data.model_dump(mode="json"))
    assert_branch_access(actor, data.branch_id)
    branch_ids = [str(data.branch_id)]
    assert_local_branch_scope(branch_ids)
    prescription_lines = (await db.scalars(select(PrescriptionLine).where(
        PrescriptionLine.prescription_id == data.prescription_id))).all()
    product_ids = [line.product_id for line in prescription_lines]
    controlled = await db.scalar(select(Product).where(
        Product.id.in_(product_ids), Product.tenant_id == actor.tenant_id,
        Product.controlled.is_(True))) if product_ids else None
    if controlled:
        await authorize(db, actor, "pharmacy.dispense.controlled")
        await authorize(db, actor, "pharmacy.dispense.approve")
    try:
        payload = data.model_dump(mode="json")
        if edge_mode_enabled():
            payload["dispense_id"] = str(uuid.uuid4())
            payload["dispenser_id"] = str(actor.user_id)
        record = await dispense_prescription(db, actor.tenant_id, actor.user_id,
                                             payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "clinical.dispense.create", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return {"id": str(record.id), "prescription_id": str(record.prescription_id),
            "status": record.status}


@router.post("/insurance/claims")
async def add_insurance_claim(data: InsuranceClaimCreate,
                              actor: CurrentActor = Depends(current_actor),
                              db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.insurance.manage")
    payload = data.model_dump(mode="json")
    branch_ids: list[str] = []
    if edge_mode_enabled():
        if not data.prescription_id:
            raise HTTPException(422, "prescription_id is required for a store-local insurance claim")
        prescription = await db.get(Prescription, data.prescription_id)
        encounter = await db.get(Encounter, prescription.encounter_id) if prescription and prescription.encounter_id else None
        if not prescription or prescription.tenant_id != actor.tenant_id or not encounter or not encounter.branch_id:
            raise HTTPException(422, "claim prescription must be linked to an assigned branch encounter")
        assert_branch_access(actor, encounter.branch_id)
        branch_ids = [str(encounter.branch_id)]
        assert_local_branch_scope(branch_ids)
        payload["claim_id"] = str(uuid.uuid4())
    try:
        claim = await create_insurance_claim(db, actor.tenant_id, payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "clinical.insurance_claim.create", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return {"id": str(claim.id), "patient_id": str(claim.patient_id),
            "insurer_name": claim.insurer_name, "amount": str(claim.amount),
            "status": claim.status}


@router.get("/insurance/claims")
async def list_insurance_claims(actor: CurrentActor = Depends(current_actor),
                                db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.insurance.manage")
    claims = (await db.scalars(select(InsuranceClaim).where(
        InsuranceClaim.tenant_id == actor.tenant_id).order_by(InsuranceClaim.created_at.desc()))).all()
    return [{"id": str(item.id), "patient_id": str(item.patient_id),
             "insurer_name": item.insurer_name, "member_number": item.member_number,
             "amount": str(item.amount), "status": item.status, "eligibility_status": item.eligibility_status,
             "preauthorization_status": item.preauthorization_status, "authorization_number": item.authorization_number,
             "approved_amount": str(item.approved_amount) if item.approved_amount is not None else None,
             "settled_amount": str(item.settled_amount) if item.settled_amount is not None else None,
             "remittance_reference": item.remittance_reference,
             "submitted_at": item.submitted_at.isoformat() if item.submitted_at else None,
             "approved_at": item.approved_at.isoformat() if item.approved_at else None,
             "paid_at": item.paid_at.isoformat() if item.paid_at else None} for item in claims]


@router.patch("/insurance/claims/{claim_id}/eligibility")
async def update_claim_eligibility(claim_id: uuid.UUID, data: InsuranceEligibilityUpdate, actor: CurrentActor = Depends(current_actor), db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.insurance.manage")
    claim = await db.get(InsuranceClaim, claim_id)
    if not claim or claim.tenant_id != actor.tenant_id:
        raise HTTPException(404, "insurance claim not found")
    claim.eligibility_status = data.eligibility_status; claim.preauthorization_status = data.preauthorization_status; claim.authorization_number = data.authorization_number
    await db.commit()
    return {"id": str(claim.id), "eligibility_status": claim.eligibility_status, "preauthorization_status": claim.preauthorization_status}


@router.patch("/insurance/claims/{claim_id}")
async def change_claim_status(claim_id: uuid.UUID, data: InsuranceClaimStatusUpdate,
                              actor: CurrentActor = Depends(current_actor),
                              db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.insurance.manage")
    claim = await db.get(InsuranceClaim, claim_id)
    if not claim or claim.tenant_id != actor.tenant_id:
        raise HTTPException(404, "insurance claim not found")
    branch_ids: list[str] = []
    if edge_mode_enabled():
        prescription = await db.get(Prescription, claim.prescription_id) if claim.prescription_id else None
        encounter = await db.get(Encounter, prescription.encounter_id) if prescription and prescription.encounter_id else None
        if not encounter or not encounter.branch_id:
            raise HTTPException(422, "claim is not linked to an assigned branch encounter")
        assert_branch_access(actor, encounter.branch_id)
        branch_ids = [str(encounter.branch_id)]
        assert_local_branch_scope(branch_ids)
    try:
        claim = await update_insurance_claim(
            db, actor.tenant_id, claim_id, data.status, data.notes, str(actor.user_id),
            approved_amount=data.approved_amount, settled_amount=data.settled_amount,
            remittance_reference=data.remittance_reference)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "clinical.insurance_claim.update", actor.user_id,
                                    branch_ids, {"claim_id": str(claim_id), "status": data.status,
                                                 "notes": data.notes, "approved_amount": str(data.approved_amount) if data.approved_amount else None,
                                                 "settled_amount": str(data.settled_amount) if data.settled_amount else None,
                                                 "remittance_reference": data.remittance_reference})
    await db.commit()
    return {"id": str(claim.id), "status": claim.status, "notes": claim.notes,
            "approved_amount": str(claim.approved_amount) if claim.approved_amount is not None else None,
            "settled_amount": str(claim.settled_amount) if claim.settled_amount is not None else None,
            "remittance_reference": claim.remittance_reference}


@router.post("/insurance/claims/{claim_id}/write-off")
async def write_off_insurance_claim(claim_id: uuid.UUID, data: ClaimWriteOffCreate,
                                    actor: CurrentActor = Depends(current_actor),
                                    db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.insurance.manage")
    try:
        result = await write_off_claim(db, actor.tenant_id, claim_id,
                                       data.model_dump(mode="json"), str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    claim = result["claim"]
    return {"id": str(claim.id), "status": claim.status,
            "written_off_amount": str(result["written_off_amount"]),
            "total_written_off": str(result["total_written_off"])}


@router.patch("/prescriptions/{prescription_id}")
async def change_prescription_status(prescription_id: uuid.UUID, data: PrescriptionStatusUpdate,
                                     actor: CurrentActor = Depends(current_actor),
                                     db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.prescriptions.create")
    try:
        prescription = await update_prescription_status(
            db, actor.tenant_id, prescription_id, data.status, data.reason, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(prescription.id), "status": prescription.status}


@router.post("/pharmacy/invoices")
async def add_pharmacy_invoice(data: PharmacyInvoiceCreate,
                               actor: CurrentActor = Depends(current_actor),
                               db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.billing.post")
    payload = data.model_dump(mode="json")
    branch_ids: list[str] = []
    if edge_mode_enabled():
        if not data.prescription_id:
            raise HTTPException(422, "prescription_id is required for a store-local pharmacy invoice")
        prescription = await db.get(Prescription, data.prescription_id)
        encounter = await db.get(Encounter, prescription.encounter_id) if prescription and prescription.encounter_id else None
        if not prescription or prescription.tenant_id != actor.tenant_id or not encounter or not encounter.branch_id:
            raise HTTPException(422, "invoice prescription must be linked to an assigned branch encounter")
        assert_branch_access(actor, encounter.branch_id)
        branch_ids = [str(encounter.branch_id)]
        assert_local_branch_scope(branch_ids)
        payload["pharmacy_invoice_id"] = str(uuid.uuid4())
    try:
        invoice = await create_pharmacy_invoice(
            db, actor.tenant_id, payload, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        await enqueue_local_command(db, actor.tenant_id, "clinical.pharmacy_invoice.create", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return {"id": str(invoice.id), "patient_id": str(invoice.patient_id),
            "description": invoice.description, "amount": str(invoice.amount),
            "paid_amount": str(invoice.paid_amount), "status": invoice.status}


@router.get("/pharmacy/invoices")
async def list_pharmacy_invoices(actor: CurrentActor = Depends(current_actor),
                                 db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.billing.read")
    invoices = (await db.scalars(select(PharmacyInvoice).where(
        PharmacyInvoice.tenant_id == actor.tenant_id).order_by(
            PharmacyInvoice.created_at.desc()))).all()
    return [{"id": str(item.id), "patient_id": str(item.patient_id),
             "description": item.description, "amount": str(item.amount),
             "paid_amount": str(item.paid_amount), "status": item.status}
            for item in invoices]


@router.post("/pharmacy/invoices/{invoice_id}/pay")
async def pay_invoice(invoice_id: uuid.UUID, data: InvoicePayment,
                      actor: CurrentActor = Depends(current_actor),
                      db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.billing.post")
    invoice = await db.get(PharmacyInvoice, invoice_id)
    if not invoice or invoice.tenant_id != actor.tenant_id:
        raise HTTPException(404, "pharmacy invoice not found")
    branch_ids: list[str] = []
    if edge_mode_enabled():
        prescription = await db.get(Prescription, invoice.prescription_id) if invoice.prescription_id else None
        encounter = await db.get(Encounter, prescription.encounter_id) if prescription and prescription.encounter_id else None
        if not encounter or not encounter.branch_id:
            raise HTTPException(422, "invoice is not linked to an assigned branch encounter")
        assert_branch_access(actor, encounter.branch_id)
        branch_ids = [str(encounter.branch_id)]
        assert_local_branch_scope(branch_ids)
    payload = data.model_dump(mode="json")
    if edge_mode_enabled():
        payload["payment_journal_id"] = str(uuid.uuid4())
    try:
        invoice = await pay_pharmacy_invoice(
            db, actor.tenant_id, invoice_id, data.amount, str(actor.user_id),
            payment_journal_id=payload.get("payment_journal_id"))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    if edge_mode_enabled():
        payload["invoice_id"] = str(invoice_id)
        await enqueue_local_command(db, actor.tenant_id, "clinical.pharmacy_invoice.pay", actor.user_id,
                                    branch_ids, payload)
    await db.commit()
    return {"id": str(invoice.id), "paid_amount": str(invoice.paid_amount),
            "status": invoice.status, "payment_method": data.payment_method}


@router.post("/pharmacy/invoices/{invoice_id}/void")
async def void_invoice(invoice_id: uuid.UUID, data: InvoiceVoidCreate,
                       actor: CurrentActor = Depends(current_actor),
                       db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "pharmacy.billing.post")
    try:
        invoice = await void_pharmacy_invoice(db, actor.tenant_id, invoice_id,
                                              data.reason, str(actor.user_id))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    await db.commit()
    return {"id": str(invoice.id), "status": invoice.status}
