import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.accounting import JournalEntry, JournalLine, Receivable
from app.models.catalog import Product
from app.models.clinical import (
    ControlledDrugLog,
    Dispense,
    DispenseLine,
    Encounter,
    InsuranceClaim,
    Patient,
    PharmacyInvoice,
    Prescription,
    PrescriptionLine,
)
from app.models.organization import Branch
from app.services.accounting import account
from app.services.audit import audit
from app.services.common import money
from app.services.inventory import allocate_stock_batch, allocate_stock_batches, adjust_stock
from app.services.service_authorization import (
    assert_service_released,
    authorize_invoice,
    ensure_pending_service_authorization,
    release_hmo_coverages_after_invoice_payment,
)


async def _patient(db: AsyncSession, tenant_id: uuid.UUID, patient_id: uuid.UUID | str) -> Patient:
    patient = await db.scalar(select(Patient).where(
        Patient.id == uuid.UUID(str(patient_id)), Patient.tenant_id == tenant_id,
        Patient.active.is_(True)))
    if not patient:
        raise ValueError("patient not found")
    return patient


async def create_patient(db: AsyncSession, tenant_id: uuid.UUID, payload: dict[str, Any],
                         device_id: str) -> Patient:
    requested_patient_id = payload.get("patient_id")
    if requested_patient_id:
        existing = await db.get(Patient, uuid.UUID(str(requested_patient_id)))
        if existing:
            if existing.tenant_id != tenant_id:
                raise ValueError("patient id belongs to a different tenant")
            return existing
    patient_fields = {key: payload.get(key) for key in (
        "full_name", "date_of_birth", "sex", "phone", "email", "address")}
    duplicate_filters = []
    if patient_fields["phone"]:
        duplicate_filters.append(Patient.phone == patient_fields["phone"])
    if patient_fields["email"]:
        duplicate_filters.append(Patient.email.ilike(str(patient_fields["email"])))
    if duplicate_filters:
        duplicate = await db.scalar(select(Patient).where(
            Patient.tenant_id == tenant_id, Patient.active.is_(True), or_(*duplicate_filters)))
        if duplicate:
            raise ValueError(f"possible duplicate patient: {duplicate.id}")
    if isinstance(patient_fields["date_of_birth"], str):
        patient_fields["date_of_birth"] = date.fromisoformat(patient_fields["date_of_birth"])
    patient = Patient(tenant_id=tenant_id,
                      patient_number=payload.get("patient_number") or f"PT-{str(uuid.uuid4())[:12].upper()}",
                      **patient_fields)
    if requested_patient_id:
        patient.id = uuid.UUID(str(requested_patient_id))
    db.add(patient)
    await db.flush()
    await audit(db, tenant_id, "patient.created", "patient", str(patient.id),
                {"patient_number": patient.patient_number, "full_name": patient.full_name}, device_id)
    return patient


async def create_encounter(db: AsyncSession, tenant_id: uuid.UUID, provider_id: uuid.UUID,
                           payload: dict[str, Any], device_id: str) -> Encounter:
    requested_encounter_id = payload.get("encounter_id")
    if requested_encounter_id:
        existing = await db.get(Encounter, uuid.UUID(str(requested_encounter_id)))
        if existing:
            if existing.tenant_id != tenant_id:
                raise ValueError("encounter id belongs to a different tenant")
            return existing
    patient = await db.scalar(select(Patient).where(
        Patient.id == uuid.UUID(str(payload["patient_id"])), Patient.tenant_id == tenant_id,
        Patient.active.is_(True)))
    if not patient:
        raise ValueError("patient not found")
    if payload.get("branch_id"):
        branch = await db.scalar(select(Branch).where(
            Branch.id == uuid.UUID(str(payload["branch_id"])), Branch.tenant_id == tenant_id,
            Branch.active.is_(True)))
        if not branch:
            raise ValueError("branch not found")
    encounter = Encounter(tenant_id=tenant_id, provider_id=provider_id,
                          patient_id=uuid.UUID(str(payload["patient_id"])),
                          branch_id=uuid.UUID(str(payload["branch_id"]))
                          if payload.get("branch_id") else None,
                          encounter_type=payload.get("encounter_type", "outpatient"),
                          diagnosis=payload.get("diagnosis"), notes=payload.get("notes"))
    if requested_encounter_id:
        encounter.id = uuid.UUID(str(requested_encounter_id))
    db.add(encounter)
    await db.flush()
    await audit(db, tenant_id, "encounter.created", "encounter", str(encounter.id),
                {"patient_id": str(patient.id), "type": encounter.encounter_type}, device_id)
    return encounter


async def create_prescription(db: AsyncSession, tenant_id: uuid.UUID, prescriber_id: uuid.UUID,
                              payload: dict[str, Any], device_id: str) -> Prescription:
    requested_prescription_id = payload.get("prescription_id")
    if requested_prescription_id:
        existing = await db.get(Prescription, uuid.UUID(str(requested_prescription_id)))
        if existing:
            if existing.tenant_id != tenant_id:
                raise ValueError("prescription id belongs to a different tenant")
            return existing
    patient = await db.scalar(select(Patient).where(
        Patient.id == uuid.UUID(str(payload["patient_id"])), Patient.tenant_id == tenant_id))
    if not patient:
        raise ValueError("patient not found")
    prescription = Prescription(tenant_id=tenant_id, prescriber_id=prescriber_id,
                                patient_id=patient.id,
                                encounter_id=uuid.UUID(str(payload["encounter_id"]))
                                if payload.get("encounter_id") else None,
                                notes=payload.get("notes"))
    if requested_prescription_id:
        prescription.id = uuid.UUID(str(requested_prescription_id))
    db.add(prescription)
    await db.flush()
    await ensure_pending_service_authorization(
        db, tenant_id=tenant_id, patient_id=patient.id, encounter_id=prescription.encounter_id,
        service_type="prescription", service_id=prescription.id, device_id=device_id,
    )
    for raw in payload["lines"]:
        product = await db.scalar(select(Product).where(
            Product.id == uuid.UUID(str(raw["product_id"])), Product.tenant_id == tenant_id,
            Product.active.is_(True)))
        if not product:
            raise ValueError("prescription product not found")
        line = PrescriptionLine(prescription_id=prescription.id,
                                product_id=uuid.UUID(str(raw["product_id"])),
                                quantity=Decimal(str(raw["quantity"])), dosage=raw["dosage"],
                                frequency=raw["frequency"], duration=raw.get("duration"),
                                instructions=raw.get("instructions"))
        if raw.get("prescription_line_id"):
            line.id = uuid.UUID(str(raw["prescription_line_id"]))
        db.add(line)
    await audit(db, tenant_id, "prescription.created", "prescription", str(prescription.id),
                {"patient_id": str(patient.id), "line_count": len(payload["lines"])}, device_id)
    return prescription


async def dispense_prescription(db: AsyncSession, tenant_id: uuid.UUID, dispenser_id: uuid.UUID,
                                payload: dict[str, Any], device_id: str) -> Dispense:
    requested_dispense_id = payload.get("dispense_id")
    if requested_dispense_id:
        existing = await db.get(Dispense, uuid.UUID(str(requested_dispense_id)))
        if existing:
            if existing.tenant_id != tenant_id:
                raise ValueError("dispense id belongs to a different tenant")
            return existing
    prescription = await db.scalar(select(Prescription).where(
        Prescription.id == uuid.UUID(str(payload["prescription_id"])),
        Prescription.tenant_id == tenant_id, Prescription.status == "active",
    ).with_for_update())
    branch = await db.scalar(select(Branch).where(
        Branch.id == uuid.UUID(str(payload["branch_id"])), Branch.tenant_id == tenant_id,
        Branch.active.is_(True)))
    if not prescription or not branch:
        raise ValueError("active prescription or branch not found")
    await assert_service_released(db, tenant_id, "prescription", prescription.id)
    raw_lines = payload.get("lines") or []
    if not raw_lines:
        raise ValueError("a dispense requires at least one line")
    prescribed: dict[uuid.UUID, Decimal] = {}
    for line in (await db.scalars(select(PrescriptionLine).where(
        PrescriptionLine.prescription_id == prescription.id))).all():
        prescribed[line.product_id] = prescribed.get(line.product_id, Decimal("0")) + Decimal(line.quantity)
    previously_dispensed: dict[uuid.UUID, Decimal] = {}
    previous_rows = (await db.execute(select(DispenseLine.product_id, DispenseLine.quantity).join(
        Dispense, Dispense.id == DispenseLine.dispense_id,
    ).where(Dispense.tenant_id == tenant_id, Dispense.prescription_id == prescription.id))).all()
    for product_id, quantity in previous_rows:
        previously_dispensed[product_id] = previously_dispensed.get(product_id, Decimal("0")) + Decimal(quantity)
    requested_by_product: dict[uuid.UUID, Decimal] = {}
    for raw in sorted(raw_lines, key=lambda item: (str(item["product_id"]), str(item.get("batch_number") or ""))):
        product_id = uuid.UUID(str(raw["product_id"]))
        quantity = Decimal(str(raw["quantity"]))
        if quantity <= 0:
            raise ValueError("dispense quantity must be positive")
        requested_by_product[product_id] = requested_by_product.get(product_id, Decimal("0")) + quantity
    for product_id, requested_quantity in requested_by_product.items():
        remaining_prescribed = prescribed.get(product_id, Decimal("0")) - previously_dispensed.get(
            product_id, Decimal("0"))
        if requested_quantity > remaining_prescribed:
            raise ValueError("dispensed quantity exceeds prescription")
    products: dict[uuid.UUID, Product] = {}
    prepared_allocations: list[tuple[Product, uuid.UUID, list[dict[str, Any]]]] = []
    for raw in sorted(raw_lines, key=lambda item: (str(item["product_id"]), str(item.get("batch_number") or ""))):
        product_id = uuid.UUID(str(raw["product_id"]))
        requested_quantity = Decimal(str(raw["quantity"]))
        product = products.get(product_id)
        if not product:
            product = await db.scalar(select(Product).where(
                Product.id == product_id, Product.tenant_id == tenant_id, Product.active.is_(True)))
            if not product:
                raise ValueError("prescribed product is not available")
            products[product_id] = product
        requested_batch = raw.get("batch_number")
        if requested_batch:
            allocations = await allocate_stock_batch(
                db, tenant_id, branch.id, product_id, str(requested_batch), requested_quantity,
            )
        else:
            allocations = await allocate_stock_batches(
                db, tenant_id, branch.id, product_id, requested_quantity, product,
            )
        if product.controlled and any(item["batch_number"] is None for item in allocations):
            raise ValueError("controlled medicine requires an available valid batch")
        prepared_allocations.append((product, product_id, allocations))

    dispense = Dispense(tenant_id=tenant_id, prescription_id=prescription.id,
                        branch_id=branch.id, dispenser_id=dispenser_id, notes=payload.get("notes"))
    if requested_dispense_id:
        dispense.id = uuid.UUID(str(requested_dispense_id))
    db.add(dispense)
    await db.flush()
    total_cost = Decimal(0)
    for product, product_id, allocations in prepared_allocations:
        for allocation in allocations:
            allocated_quantity = Decimal(allocation["quantity"])
            movement = await adjust_stock(db, tenant_id, {
                "branch_id": str(branch.id), "product_id": str(product_id),
                "quantity": str(-allocated_quantity), "movement_type": "dispense",
                "batch_number": allocation["batch_number"],
                "reason": str(prescription.id),
            }, device_id, "dispense", dispense.id)
            total_cost += Decimal(str(movement["unit_cost"])) * allocated_quantity
            db.add(DispenseLine(dispense_id=dispense.id, product_id=product_id,
                                quantity=allocated_quantity, batch_number=allocation["batch_number"]))
            if product.controlled:
                db.add(ControlledDrugLog(
                    tenant_id=tenant_id, dispense_id=dispense.id, product_id=product.id,
                    batch_number=allocation["batch_number"], quantity=allocated_quantity,
                    patient_id=prescription.patient_id, prescriber_id=prescription.prescriber_id,
                    dispenser_id=dispenser_id, reason="prescription dispense"))
    prescription.status = "dispensed"
    total_cost = total_cost.quantize(Decimal("0.01"))
    journal_id = None
    if total_cost:
        cogs = await account(db, tenant_id, "5000", "Cost of goods sold", "expense")
        inventory = await account(db, tenant_id, "1200", "Inventory asset", "asset")
        journal = JournalEntry(tenant_id=tenant_id, reference_type="pharmacy_dispense",
                               reference_id=dispense.id,
                               description=f"Pharmacy dispense cost: {prescription.id}")
        db.add(journal)
        await db.flush()
        db.add(JournalLine(journal_entry_id=journal.id, account_id=cogs.id,
                           debit=total_cost, credit=0))
        db.add(JournalLine(journal_entry_id=journal.id, account_id=inventory.id,
                           debit=0, credit=total_cost))
        journal_id = str(journal.id)
    await audit(db, tenant_id, "prescription.dispensed", "dispense", str(dispense.id), {
        "prescription_id": str(prescription.id), "cost_of_goods_sold": str(total_cost),
        "journal_entry_id": journal_id,
    }, device_id)
    return dispense


async def create_insurance_claim(db: AsyncSession, tenant_id: uuid.UUID,
                                 payload: dict[str, Any], device_id: str) -> InsuranceClaim:
    requested_claim_id = payload.get("claim_id")
    if requested_claim_id:
        existing = await db.get(InsuranceClaim, uuid.UUID(str(requested_claim_id)))
        if existing:
            if existing.tenant_id != tenant_id:
                raise ValueError("insurance claim id belongs to a different tenant")
            return existing
    patient = await db.scalar(select(Patient).where(
        Patient.id == uuid.UUID(str(payload["patient_id"])), Patient.tenant_id == tenant_id,
        Patient.active.is_(True)))
    if not patient:
        raise ValueError("patient not found")
    claim = InsuranceClaim(
        tenant_id=tenant_id, patient_id=patient.id,
        prescription_id=uuid.UUID(str(payload["prescription_id"])) if payload.get("prescription_id") else None,
        insurer_name=payload["insurer_name"], member_number=payload["member_number"],
        amount=Decimal(str(payload["amount"])), notes=payload.get("notes"),
        submitted_at=datetime.now(timezone.utc),
    )
    if requested_claim_id:
        claim.id = uuid.UUID(str(requested_claim_id))
    db.add(claim)
    await db.flush()
    await audit(db, tenant_id, "insurance_claim.created", "insurance_claim", str(claim.id), {
        "patient_id": str(patient.id), "insurer_name": claim.insurer_name,
        "amount": str(claim.amount),
    }, device_id)
    return claim


async def update_insurance_claim(db: AsyncSession, tenant_id: uuid.UUID, claim_id: uuid.UUID,
                                 status: str, notes: str | None, device_id: str, *,
                                 approved_amount: Decimal | None = None,
                                 settled_amount: Decimal | None = None,
                                 remittance_reference: str | None = None) -> InsuranceClaim:
    claim = await db.scalar(select(InsuranceClaim).where(
        InsuranceClaim.id == claim_id, InsuranceClaim.tenant_id == tenant_id))
    if not claim or status not in {"submitted", "approved", "rejected", "paid"}:
        raise ValueError("insurance claim not found or status is invalid")
    allowed = {"submitted": {"submitted", "approved", "rejected"},
               "approved": {"approved", "paid", "rejected"},
               "paid": {"paid"}, "rejected": {"rejected", "submitted"}}
    if status not in allowed.get(claim.status, set()):
        raise ValueError(f"invalid claim transition from {claim.status} to {status}")
    if status == "approved":
        approved_amount = approved_amount or claim.amount
        if approved_amount > claim.amount:
            raise ValueError("approved amount cannot exceed the claim amount")
        claim.approved_amount = approved_amount
        claim.approved_at = datetime.now(timezone.utc)
    if status == "paid":
        limit = claim.approved_amount or claim.amount
        settled_amount = settled_amount or limit
        if settled_amount > limit:
            raise ValueError("settled amount cannot exceed the approved amount")
        if not remittance_reference:
            raise ValueError("a remittance reference is required before settling a claim")
        invoice = await db.scalar(select(PharmacyInvoice).where(
            PharmacyInvoice.tenant_id == tenant_id, PharmacyInvoice.claim_id == claim.id).with_for_update())
        if invoice:
            outstanding = invoice.amount - invoice.paid_amount
            if settled_amount > outstanding:
                raise ValueError("settled amount exceeds the linked pharmacy invoice balance")
            await pay_pharmacy_invoice(db, tenant_id, invoice.id, settled_amount, device_id,
                                       receipt_account_code="1020", receipt_account_name="HMO remittance clearing")
        else:
            # No linked invoice (lab, radiology, generic, or unlinked claims):
            # the remittance must still enter the ledger. There is no subledger
            # document to relieve, so the receivable control is credited
            # directly; the ledger-controls panel detects resulting drift.
            await _post_claim_settlement(db, tenant_id, claim, settled_amount, device_id)
        claim.settled_amount = settled_amount
        claim.remittance_reference = remittance_reference
        claim.paid_at = datetime.now(timezone.utc)
    claim.status = status
    if notes:
        claim.notes = notes
    await audit(db, tenant_id, "insurance_claim.status_changed", "insurance_claim", str(claim.id),
                {"status": status, "notes": notes, "approved_amount": str(claim.approved_amount) if claim.approved_amount else None,
                 "settled_amount": str(claim.settled_amount) if claim.settled_amount else None,
                 "remittance_reference": claim.remittance_reference}, device_id)
    return claim


async def _post_claim_settlement(db: AsyncSession, tenant_id: uuid.UUID, claim: InsuranceClaim,
                                 settled_amount: Decimal, device_id: str) -> None:
    clearing = await account(db, tenant_id, "1020", "HMO remittance clearing", "asset")
    receivable = await account(db, tenant_id, "1100", "Patient receivables", "asset")
    journal = JournalEntry(
        tenant_id=tenant_id, reference_type="insurance_claim_settlement",
        reference_id=claim.id,
        description=f"HMO settlement {claim.insurer_name}: {claim.remittance_reference}"[:240])
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=clearing.id,
                       debit=money(settled_amount), credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=receivable.id,
                       debit=0, credit=money(settled_amount)))
    await audit(db, tenant_id, "insurance_claim.settled", "insurance_claim", str(claim.id), {
        "amount": str(money(settled_amount)),
        "journal_entry_id": str(journal.id),
    }, device_id)


async def _claim_written_off_total(db: AsyncSession, tenant_id: uuid.UUID,
                                   claim_id: uuid.UUID) -> Decimal:
    """Cumulative prior write-offs: the credit side of this claim's write-off journals."""
    total = await db.scalar(
        select(func.coalesce(func.sum(JournalLine.credit), 0)).join(
            JournalEntry, JournalEntry.id == JournalLine.journal_entry_id).where(
            JournalEntry.tenant_id == tenant_id,
            JournalEntry.reference_type == "insurance_claim_write_off",
            JournalEntry.reference_id == claim_id))
    return Decimal(total or 0)


async def write_off_claim(db: AsyncSession, tenant_id: uuid.UUID, claim_id: uuid.UUID,
                          payload: dict[str, Any], device_id: str) -> dict[str, Any]:
    """Write off an uncollectible claim balance with an explicit ledger posting.

    The claim stays in its own state machine; only the uncollected remainder
    (claim amount minus settlements minus prior write-offs) can be written off.
    """
    claim = await db.scalar(select(InsuranceClaim).where(
        InsuranceClaim.id == claim_id, InsuranceClaim.tenant_id == tenant_id).with_for_update())
    if not claim:
        raise ValueError("insurance claim not found")
    reason = str(payload.get("reason") or "").strip()
    if len(reason) < 2:
        raise ValueError("a reason is required to write off a claim")
    amount = money(payload.get("amount"))
    if amount <= 0:
        raise ValueError("write-off amount must be positive")
    written_off = await _claim_written_off_total(db, tenant_id, claim.id)
    writeoffable = Decimal(claim.amount) - Decimal(claim.settled_amount or 0) - written_off
    if amount > writeoffable:
        raise ValueError("write-off exceeds the uncollected claim balance")
    expense = await account(db, tenant_id, "5900", "Insurance claim write-offs", "expense")
    receivable = await account(db, tenant_id, "1100", "Patient receivables", "asset")
    journal = JournalEntry(
        tenant_id=tenant_id, reference_type="insurance_claim_write_off",
        reference_id=claim.id,
        description=f"Claim write-off {claim.insurer_name}: {reason}"[:240])
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=expense.id,
                       debit=amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=receivable.id,
                       debit=0, credit=amount))
    await audit(db, tenant_id, "insurance_claim.write_off", "insurance_claim", str(claim.id), {
        "amount": str(amount), "reason": reason, "journal_entry_id": str(journal.id),
        "cumulative_written_off": str(written_off + amount),
    }, device_id)
    return {"claim": claim, "written_off_amount": amount,
            "total_written_off": written_off + amount}


async def update_prescription_status(db: AsyncSession, tenant_id: uuid.UUID,
                                     prescription_id: uuid.UUID, status: str,
                                     reason: str, device_id: str) -> Prescription:
    prescription = await db.scalar(select(Prescription).where(
        Prescription.id == prescription_id, Prescription.tenant_id == tenant_id))
    if not prescription or status not in {"active", "cancelled"}:
        raise ValueError("prescription not found or status is invalid")
    if prescription.status == "dispensed":
        raise ValueError("dispensed prescriptions cannot be changed")
    prescription.status = status
    await audit(db, tenant_id, f"prescription.{status}", "prescription", str(prescription.id),
                {"reason": reason}, device_id)
    return prescription


async def create_pharmacy_invoice(db: AsyncSession, tenant_id: uuid.UUID,
                                  payload: dict[str, Any], device_id: str) -> PharmacyInvoice:
    requested_invoice_id = payload.get("pharmacy_invoice_id")
    if requested_invoice_id:
        existing = await db.get(PharmacyInvoice, uuid.UUID(str(requested_invoice_id)))
        if existing:
            if existing.tenant_id != tenant_id:
                raise ValueError("pharmacy invoice id belongs to a different tenant")
            return existing
    patient = await _patient(db, tenant_id, payload["patient_id"])
    prescription_id = uuid.UUID(str(payload["prescription_id"])) if payload.get("prescription_id") else None
    claim_id = uuid.UUID(str(payload["claim_id"])) if payload.get("claim_id") else None
    if prescription_id:
        prescription = await db.get(Prescription, prescription_id)
        if not prescription or prescription.tenant_id != tenant_id or prescription.patient_id != patient.id:
            raise ValueError("pharmacy invoice prescription is not available for this patient")
    if claim_id:
        claim = await db.get(InsuranceClaim, claim_id)
        if not claim or claim.tenant_id != tenant_id or claim.patient_id != patient.id:
            raise ValueError("pharmacy invoice claim is not available for this patient")
    invoice = PharmacyInvoice(tenant_id=tenant_id, patient_id=patient.id,
                              prescription_id=prescription_id, claim_id=claim_id,
                              description=payload["description"], amount=Decimal(str(payload["amount"])))
    if requested_invoice_id:
        invoice.id = uuid.UUID(str(requested_invoice_id))
    db.add(invoice)
    await db.flush()
    if prescription_id:
        await ensure_pending_service_authorization(
            db, tenant_id=tenant_id, patient_id=patient.id,
            encounter_id=prescription.encounter_id if prescription else None,
            service_type="prescription", service_id=prescription_id,
            pharmacy_invoice_id=invoice.id, device_id=device_id,
        )
    receivable = await account(db, tenant_id, "1100", "Patient receivables", "asset")
    revenue = await account(db, tenant_id, "4010", "Pharmacy revenue", "income")
    journal = JournalEntry(tenant_id=tenant_id, reference_type="pharmacy_invoice",
                           reference_id=invoice.id, description=invoice.description)
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=receivable.id,
                       debit=invoice.amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=revenue.id,
                       debit=0, credit=invoice.amount))
    db.add(Receivable(tenant_id=tenant_id, reference=f"PH-{invoice.id}",
                      description=invoice.description, amount=invoice.amount,
                      branch_id=getattr(invoice, "branch_id", None),
                      source_type="pharmacy_invoice", source_id=invoice.id,
                      source_journal_entry_id=journal.id))
    await audit(db, tenant_id, "pharmacy_invoice.created", "pharmacy_invoice", str(invoice.id),
                {"patient_id": str(invoice.patient_id), "amount": str(invoice.amount)}, device_id)
    return invoice


async def pay_pharmacy_invoice(db: AsyncSession, tenant_id: uuid.UUID, invoice_id: uuid.UUID,
                               amount: Decimal, device_id: str,
                               payment_journal_id: uuid.UUID | str | None = None,
                               receipt_account_code: str = "1000",
                               receipt_account_name: str = "Cash") -> PharmacyInvoice:
    invoice = await db.scalar(select(PharmacyInvoice).where(
        PharmacyInvoice.id == invoice_id, PharmacyInvoice.tenant_id == tenant_id).with_for_update())
    if payment_journal_id:
        existing_journal = await db.get(JournalEntry, uuid.UUID(str(payment_journal_id)))
        if existing_journal:
            if existing_journal.tenant_id != tenant_id or existing_journal.reference_id != invoice_id:
                raise ValueError("invoice payment id belongs to a different transaction")
            if not invoice:
                raise ValueError("pharmacy invoice not found")
            return invoice
    if not invoice or amount <= 0 or invoice.paid_amount + amount > invoice.amount:
        raise ValueError("invalid pharmacy invoice payment")
    invoice.paid_amount += amount
    invoice.status = "paid" if invoice.paid_amount >= invoice.amount else "partially_paid"
    cash = await account(db, tenant_id, receipt_account_code, receipt_account_name, "asset")
    receivable = await account(db, tenant_id, "1100", "Patient receivables", "asset")
    journal = JournalEntry(tenant_id=tenant_id, reference_type="pharmacy_invoice_payment",
                           reference_id=invoice.id, description="Pharmacy invoice payment")
    if payment_journal_id:
        journal.id = uuid.UUID(str(payment_journal_id))
    db.add(journal)
    await db.flush()
    db.add(JournalLine(journal_entry_id=journal.id, account_id=cash.id,
                       debit=amount, credit=0))
    db.add(JournalLine(journal_entry_id=journal.id, account_id=receivable.id,
                       debit=0, credit=amount))
    ledger = await db.scalar(select(Receivable).where(
        Receivable.tenant_id == tenant_id, Receivable.source_type == "pharmacy_invoice",
        Receivable.source_id == invoice.id,
        Receivable.status.in_(("open", "partially_paid")),
    ).with_for_update())
    if ledger:
        ledger.received_amount += amount
        ledger.status = "paid" if ledger.received_amount >= ledger.amount else "partially_paid"
    await audit(db, tenant_id, "pharmacy_invoice.paid", "pharmacy_invoice", str(invoice.id),
                {"amount": str(amount), "status": invoice.status}, device_id)
    if invoice.status == "paid":
        await authorize_invoice(db, tenant_id, invoice_kind="pharmacy", invoice_id=invoice.id,
                                source="settled_invoice", device_id=device_id)
    else:
        await release_hmo_coverages_after_invoice_payment(
            db, tenant_id, invoice_kind="pharmacy", invoice_id=invoice.id,
            device_id=device_id,
        )
    return invoice


async def void_pharmacy_invoice(db: AsyncSession, tenant_id: uuid.UUID, invoice_id: uuid.UUID,
                                reason: str, device_id: str) -> PharmacyInvoice:
    """Void an unpaid pharmacy invoice with a mirrored reversal journal (M6).

    Dispensed stock is a dispense-workflow concern; this reverses only the
    invoice's revenue and receivable. An invoice attached to a live insurance
    claim must stay: reject the claim first so settlement cannot chase a void
    document.
    """
    invoice = await db.scalar(select(PharmacyInvoice).where(
        PharmacyInvoice.id == invoice_id, PharmacyInvoice.tenant_id == tenant_id).with_for_update())
    if not invoice or invoice.status == "voided":
        raise ValueError("pharmacy invoice not found")
    if Decimal(invoice.paid_amount or 0) > 0:
        raise ValueError("a paid or partially paid invoice cannot be voided; "
                         "refund it through the payment workflow")
    if not reason or not reason.strip():
        raise ValueError("a reason is required to void an invoice")
    if invoice.claim_id:
        claim = await db.get(InsuranceClaim, invoice.claim_id)
        if claim and claim.status in {"submitted", "approved"}:
            raise ValueError("reject the insurance claim before voiding this invoice")
    ledger = await db.scalar(select(Receivable).where(
        Receivable.tenant_id == tenant_id, Receivable.source_type == "pharmacy_invoice",
        Receivable.source_id == invoice.id).with_for_update())
    original = None
    if ledger and ledger.source_journal_entry_id:
        original = await db.scalar(select(JournalEntry).where(
            JournalEntry.id == ledger.source_journal_entry_id,
            JournalEntry.tenant_id == tenant_id).with_for_update())
    if not original:
        original = await db.scalar(select(JournalEntry).where(
            JournalEntry.tenant_id == tenant_id, JournalEntry.reference_type == "pharmacy_invoice",
            JournalEntry.reference_id == invoice.id).with_for_update())
    if not original:
        raise ValueError("the recognition journal for this invoice is missing")
    if original.reversed_by_id:
        raise ValueError("this invoice has already been voided")
    lines = (await db.scalars(select(JournalLine).where(
        JournalLine.journal_entry_id == original.id))).all()
    if not lines:
        raise ValueError("the recognition journal has no lines to reverse")
    reversal = JournalEntry(tenant_id=tenant_id, reference_type="pharmacy_invoice_void",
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
    await audit(db, tenant_id, "pharmacy_invoice.voided", "pharmacy_invoice", str(invoice.id),
                {"reversal_journal_id": str(reversal.id)}, device_id, reason=reason.strip())
    return invoice
