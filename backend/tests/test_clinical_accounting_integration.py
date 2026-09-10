import uuid
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers every table for the test schema
from app.models.accounting import Account, JournalEntry, JournalLine, Receivable
from app.models.base import Base
from app.models.catalog import Product
from app.models.clinical import DispenseLine, Encounter, Patient
from app.models.inventory import ProductBatch, StockBalance
from app.models.hospital import (Appointment, ClinicalInvoice, ConsultationFeePolicy, DiagnosticTest,
                                 ProviderSchedule, ServiceAuthorization)
from app.models.organization import Branch, Employee, Tenant
from app.models.user import User
from app.services.clinical import (
    create_pharmacy_invoice,
    create_prescription,
    dispense_prescription,
    pay_pharmacy_invoice,
)
from app.services.dashboard import staff_dashboard
from app.services.hospital import (
    assign_appointment_clinician,
    cancel_appointment_billing,
    check_in_appointment,
    clinical_invoice_is_collectible,
    clinician_availability,
    create_appointment,
    create_lab_order,
    create_radiology_order,
    pay_clinical_invoice,
)
from app.services.inventory import adjust_stock
from app.services.manual_clinical_payments import submit_transfer, verify_transfer
from app.services.service_authorization import verify_hmo_service_coverage


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def clinical_fixture(db):
    tenant = Tenant(name="Clinical Tenant", slug=f"clinical-{uuid.uuid4().hex[:8]}")
    user = User(email=f"clinician-{uuid.uuid4().hex[:8]}@example.test", password_hash="test",
                full_name="Clinical User")
    db.add_all([tenant, user])
    await db.flush()
    branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
    patient = Patient(tenant_id=tenant.id, patient_number="P-001", full_name="Test Patient")
    db.add_all([branch, patient])
    await db.flush()
    encounter = Encounter(tenant_id=tenant.id, patient_id=patient.id, provider_id=user.id,
                          branch_id=branch.id)
    db.add(encounter)
    await db.flush()
    return tenant, user, branch, patient, encounter


@pytest.mark.asyncio
async def test_diagnostic_orders_create_tenant_scoped_invoices_receivables_and_revenue_journals():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, _branch, patient, encounter = await clinical_fixture(db)
        test = DiagnosticTest(tenant_id=tenant.id, code="FBC", name="Full blood count",
                              specimen_type="blood", standard_price=Decimal("1250.00"))
        db.add(test)
        await db.flush()
        lab = await create_lab_order(db, tenant.id, user.id, {
            "patient_id": str(patient.id), "encounter_id": str(encounter.id),
            "test_catalog_id": str(test.id),
        }, "test-device")
        radiology = await create_radiology_order(db, tenant.id, user.id, {
            "patient_id": str(patient.id), "encounter_id": str(encounter.id),
            "study_name": "Chest X-ray", "charge_amount": "7500.00",
        }, "test-device")
        await db.commit()

        invoices = (await db.scalars(select(ClinicalInvoice).where(
            ClinicalInvoice.tenant_id == tenant.id))).all()
        receivables = (await db.scalars(select(Receivable).where(
            Receivable.tenant_id == tenant.id))).all()
        journals = (await db.scalars(select(JournalEntry).where(
            JournalEntry.tenant_id == tenant.id).order_by(JournalEntry.reference_type))).all()
        lab_revenue = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "4110"))
        radiology_revenue = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "4120"))

        assert lab.invoice_id in {invoice.id for invoice in invoices}
        assert radiology.invoice_id in {invoice.id for invoice in invoices}
        assert lab.charge_amount == Decimal("1250.00")
        assert radiology.charge_amount == Decimal("7500.00")
        assert sum(item.amount for item in receivables) == Decimal("8750.00")
        assert {item.reference_type for item in journals} == {"lab_order", "radiology_order"}
        assert lab_revenue is not None and radiology_revenue is not None

        lab_invoice = await db.get(ClinicalInvoice, lab.invoice_id)
        await pay_clinical_invoice(db, tenant.id, lab_invoice.id, Decimal("1250.00"), "test-device")
        await db.commit()
        payment = await db.scalar(select(JournalEntry).where(
            JournalEntry.tenant_id == tenant.id,
            JournalEntry.reference_type == "clinical_invoice_payment",
            JournalEntry.reference_id == lab_invoice.id))
        assert payment is not None
        authorization = await db.scalar(select(ServiceAuthorization).where(
            ServiceAuthorization.service_type == "lab_order",
            ServiceAuthorization.service_id == lab.id,
        ))
        assert authorization is not None and authorization.status == "authorized"
    await engine.dispose()


@pytest.mark.asyncio
async def test_pharmacy_dispense_posts_batch_cost_to_the_tenant_inventory_and_cogs_accounts():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, patient, encounter = await clinical_fixture(db)
        product = Product(tenant_id=tenant.id, sku="MED-001", name="Test medicine",
                          selling_price=Decimal("20.00"), cost_price=Decimal("7.50"))
        db.add(product)
        await db.flush()
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(product.id), "quantity": "4",
            "movement_type": "receive", "batch_number": "BATCH-1", "unit_cost": "6.25",
        }, "test-device")
        prescription = await create_prescription(db, tenant.id, user.id, {
            "patient_id": str(patient.id), "encounter_id": str(encounter.id),
            "lines": [{"product_id": str(product.id), "quantity": "2", "dosage": "one",
                       "frequency": "daily"}],
        }, "test-device")
        with pytest.raises(ValueError, match="awaiting verified payment"):
            await dispense_prescription(db, tenant.id, user.id, {
                "prescription_id": str(prescription.id), "branch_id": str(branch.id),
                "lines": [{"product_id": str(product.id), "quantity": "2", "batch_number": "BATCH-1"}],
            }, "test-device")
        invoice = await create_pharmacy_invoice(db, tenant.id, {
            "patient_id": str(patient.id), "prescription_id": str(prescription.id),
            "description": "Prescription medicine", "amount": "40.00",
        }, "test-device")
        await pay_pharmacy_invoice(db, tenant.id, invoice.id, Decimal("40.00"), "test-device")
        dispense = await dispense_prescription(db, tenant.id, user.id, {
            "prescription_id": str(prescription.id), "branch_id": str(branch.id),
            "lines": [{"product_id": str(product.id), "quantity": "2", "batch_number": "BATCH-1"}],
        }, "test-device")
        await db.commit()

        journal = await db.scalar(select(JournalEntry).where(
            JournalEntry.tenant_id == tenant.id, JournalEntry.reference_type == "pharmacy_dispense",
            JournalEntry.reference_id == dispense.id))
        assert journal is not None
        lines = (await db.scalars(select(JournalLine).where(
            JournalLine.journal_entry_id == journal.id))).all()
        cogs = await db.scalar(select(Account).where(Account.tenant_id == tenant.id, Account.code == "5000"))
        inventory = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "1200"))

        assert cogs is not None and inventory is not None
        authorization = await db.scalar(select(ServiceAuthorization).where(
            ServiceAuthorization.service_type == "prescription",
            ServiceAuthorization.service_id == prescription.id,
        ))
        assert invoice.status == "paid"
        assert authorization is not None and authorization.status == "authorized"
        assert {(line.account_id, line.debit, line.credit) for line in lines} == {
            (cogs.id, Decimal("12.50"), Decimal("0.00")),
            (inventory.id, Decimal("0.00"), Decimal("12.50")),
        }
    await engine.dispose()


@pytest.mark.asyncio
async def test_dispense_rejects_expired_stock_and_duplicate_quantities():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, patient, encounter = await clinical_fixture(db)
        expired = Product(tenant_id=tenant.id, sku="EXPIRED-MED", name="Expired medicine",
                          selling_price=Decimal("20.00"), cost_price=Decimal("7.50"))
        db.add(expired)
        await db.flush()
        await adjust_stock(db, tenant.id, {
            "branch_id": str(branch.id), "product_id": str(expired.id), "quantity": "10",
            "movement_type": "receive", "batch_number": "EXPIRED-1",
            "expiry_date": "2020-01-01", "unit_cost": "6.25",
        }, "test-device")
        prescription = await create_prescription(db, tenant.id, user.id, {
            "patient_id": str(patient.id), "encounter_id": str(encounter.id),
            "lines": [{"product_id": str(expired.id), "quantity": "2", "dosage": "one",
                       "frequency": "daily"}],
        }, "test-device")
        invoice = await create_pharmacy_invoice(db, tenant.id, {
            "patient_id": str(patient.id), "prescription_id": str(prescription.id),
            "description": "Expired medicine", "amount": "40.00",
        }, "test-device")
        await pay_pharmacy_invoice(db, tenant.id, invoice.id, Decimal("40.00"), "test-device")

        with pytest.raises(ValueError, match="sellable stock"):
            await dispense_prescription(db, tenant.id, user.id, {
                "prescription_id": str(prescription.id), "branch_id": str(branch.id),
                "lines": [{"product_id": str(expired.id), "quantity": "2"}],
            }, "test-device")
        with pytest.raises(ValueError, match="exceeds prescription"):
            await dispense_prescription(db, tenant.id, user.id, {
                "prescription_id": str(prescription.id), "branch_id": str(branch.id),
                "lines": [
                    {"product_id": str(expired.id), "quantity": "2"},
                    {"product_id": str(expired.id), "quantity": "2"},
                ],
            }, "test-device")

        balance = await db.scalar(select(StockBalance).where(StockBalance.product_id == expired.id))
        batch = await db.scalar(select(ProductBatch).where(ProductBatch.product_id == expired.id))
        dispense_lines = (await db.scalars(select(DispenseLine))).all()
        assert balance.quantity == Decimal("10.000")
        assert batch.quantity == Decimal("10.000")
        assert dispense_lines == []
    await engine.dispose()


@pytest.mark.asyncio
async def test_partial_pharmacy_payments_reconcile_the_receivable():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, _user, _branch, patient, _encounter = await clinical_fixture(db)
        invoice = await create_pharmacy_invoice(db, tenant.id, {
            "patient_id": str(patient.id), "description": "Pharmacy service", "amount": "100.00",
        }, "test-device")
        await pay_pharmacy_invoice(db, tenant.id, invoice.id, Decimal("40.00"), "test-device")
        await pay_pharmacy_invoice(db, tenant.id, invoice.id, Decimal("60.00"), "test-device")
        await db.commit()

        ledger = await db.scalar(select(Receivable).where(
            Receivable.tenant_id == tenant.id, Receivable.source_type == "pharmacy_invoice",
            Receivable.source_id == invoice.id))
        assert invoice.status == "paid"
        assert ledger.received_amount == Decimal("100.00")
        assert ledger.status == "paid"
    await engine.dispose()


@pytest.mark.asyncio
async def test_consultation_requires_clearance_before_atomic_assignment_and_check_in():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, patient, _encounter = await clinical_fixture(db)
        db.add(Employee(tenant_id=tenant.id, user_id=user.id, branch_id=branch.id,
                        employee_number="DOC-001", name="Clinical User",
                        email=user.email, role="doctor"))
        db.add(ConsultationFeePolicy(
            tenant_id=tenant.id, amount=Decimal("5000.00"), currency="NGN",
            configured_by=user.id, effective_from=datetime.now(timezone.utc),
        ))
        await db.flush()
        appointment = await create_appointment(db, tenant.id, user.id, {
            "patient_id": str(patient.id), "branch_id": str(branch.id),
            "clinician_id": str(user.id), "scheduled_for": "2030-01-01T09:00:00+00:00",
            "duration_minutes": 30,
        }, "test-device")
        assert appointment.status == "pending_payment"
        assert appointment.clinician_id is None and appointment.preferred_clinician_id == user.id
        with pytest.raises(ValueError, match="awaiting verified payment"):
            await assign_appointment_clinician(
                db, tenant.id, appointment_id=appointment.id, clinician_id=user.id,
                device_id="test-device")
        await pay_clinical_invoice(db, tenant.id, appointment.consultation_invoice_id,
                                   Decimal("5000.00"), "test-device")
        appointment = await assign_appointment_clinician(
            db, tenant.id, appointment_id=appointment.id, clinician_id=user.id,
            device_id="test-device")
        assert appointment.status == "assigned" and appointment.clinician_id == user.id
        appointment, encounter = await check_in_appointment(
            db, tenant.id, user.id, appointment.id, "test-device")
        assert appointment.status == "checked_in" and encounter.provider_id == user.id
    await engine.dispose()


@pytest.mark.asyncio
async def test_cancelling_an_unpaid_appointment_voids_its_invoice_and_receivable():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, patient, _encounter = await clinical_fixture(db)
        db.add(Employee(tenant_id=tenant.id, user_id=user.id, branch_id=branch.id,
                        employee_number="DOC-CANCEL", name="Clinical User", email=user.email,
                        role="doctor"))
        db.add(ConsultationFeePolicy(tenant_id=tenant.id, amount=Decimal("3000.00"),
                                    currency="NGN", configured_by=user.id,
                                    effective_from=datetime.now(timezone.utc)))
        await db.flush()
        appointment = await create_appointment(db, tenant.id, user.id, {
            "patient_id": str(patient.id), "branch_id": str(branch.id),
            "clinician_id": str(user.id), "scheduled_for": "2030-01-01T09:00:00+00:00",
            "duration_minutes": 30,
        }, "test-device")
        appointment.status = "cancelled"
        requires_refund = await cancel_appointment_billing(
            db, tenant.id, appointment=appointment, reason="Cancelled by patient",
            actor_id=user.id, device_id="test-device",
        )
        await db.flush()

        invoice = await db.get(ClinicalInvoice, appointment.consultation_invoice_id)
        authorization = await db.scalar(select(ServiceAuthorization).where(
            ServiceAuthorization.service_id == appointment.id))
        receivable = await db.scalar(select(Receivable).where(
            Receivable.source_id == appointment.consultation_invoice_id))
        original = await db.scalar(select(JournalEntry).where(
            JournalEntry.reference_type == "clinical_invoice",
            JournalEntry.reference_id == appointment.consultation_invoice_id))

        assert requires_refund is False
        assert invoice.status == "voided"
        assert authorization.status == "cancelled"
        assert receivable.status == "voided"
        assert original.reversed_by_id is not None
    await engine.dispose()


@pytest.mark.asyncio
async def test_legacy_no_show_appointment_invoice_is_not_collectible_without_authorization():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, patient, _encounter = await clinical_fixture(db)
        invoice = ClinicalInvoice(tenant_id=tenant.id, patient_id=patient.id,
                                  description="Consultation fee", amount=Decimal("3000.00"),
                                  paid_amount=Decimal("0.00"), status="unpaid")
        db.add(invoice)
        await db.flush()
        db.add(Appointment(tenant_id=tenant.id, patient_id=patient.id, branch_id=branch.id,
                           preferred_clinician_id=user.id,
                           scheduled_for=datetime(2030, 1, 1, 9, tzinfo=timezone.utc),
                           status="no_show", consultation_invoice_id=invoice.id))
        await db.flush()

        assert not await clinical_invoice_is_collectible(db, tenant.id, invoice)
    await engine.dispose()


@pytest.mark.asyncio
async def test_clinical_role_dashboards_do_not_return_inventory_awareness():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, _branch, _patient, _encounter = await clinical_fixture(db)
        nurse = await staff_dashboard(db, tenant.id, user.id, "nurse", set())
        doctor = await staff_dashboard(db, tenant.id, user.id, "doctor", set())

        assert nurse["kind"] == "nursing" and nurse["awareness"] is None
        assert doctor["kind"] == "clinical" and doctor["awareness"] is None
        assert not any("stock" in metric["label"].lower() for metric in nurse["metrics"])
        assert not any("stock" in metric["label"].lower() for metric in doctor["metrics"])
    await engine.dispose()


@pytest.mark.asyncio
async def test_clinician_availability_respects_working_hours_and_leave():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, branch, _patient, _encounter = await clinical_fixture(db)
        db.add(Employee(tenant_id=tenant.id, user_id=user.id, branch_id=branch.id,
                        employee_number="DOC-AVAIL", name="Clinical User", email=user.email,
                        role="doctor"))
        db.add(ProviderSchedule(tenant_id=tenant.id, clinician_id=user.id, branch_id=branch.id,
                                weekday=0, start_time=datetime.strptime("09:00", "%H:%M").time(),
                                end_time=datetime.strptime("17:00", "%H:%M").time(),
                                schedule_type="working"))
        await db.flush()
        slot = datetime(2030, 1, 7, 10, tzinfo=timezone.utc)  # Monday
        available = await clinician_availability(
            db, tenant.id, branch_id=branch.id, clinician_id=user.id, scheduled_for=slot,
            duration_minutes=30,
        )
        assert available["available"] is True
        outside_hours = await clinician_availability(
            db, tenant.id, branch_id=branch.id, clinician_id=user.id,
            scheduled_for=slot.replace(hour=8), duration_minutes=30,
        )
        assert outside_hours["available"] is False
        assert outside_hours["reason"] == "outside_working_hours"
        db.add(ProviderSchedule(tenant_id=tenant.id, clinician_id=user.id, branch_id=branch.id,
                                schedule_type="leave", effective_from=slot.date(),
                                effective_to=slot.date()))
        await db.flush()
        on_leave = await clinician_availability(
            db, tenant.id, branch_id=branch.id, clinician_id=user.id, scheduled_for=slot,
            duration_minutes=30,
        )
        assert on_leave["available"] is False
        assert on_leave["reason"] == "leave"
    await engine.dispose()


@pytest.mark.asyncio
async def test_hmo_service_cover_releases_only_after_verified_copay_is_paid():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, _branch, patient, encounter = await clinical_fixture(db)
        test = DiagnosticTest(tenant_id=tenant.id, code="HMO-FBC", name="HMO blood count",
                              specimen_type="blood", standard_price=Decimal("1250.00"))
        db.add(test)
        await db.flush()
        lab = await create_lab_order(db, tenant.id, user.id, {
            "patient_id": str(patient.id), "encounter_id": str(encounter.id),
            "test_catalog_id": str(test.id),
        }, "test-device")
        authorization = await db.scalar(select(ServiceAuthorization).where(
            ServiceAuthorization.service_type == "lab_order",
            ServiceAuthorization.service_id == lab.id,
        ))
        coverage = await verify_hmo_service_coverage(
            db, tenant.id, service_authorization_id=authorization.id, actor_id=user.id,
            payload={"provider_name": "Example HMO", "hmo_member_id": "HMO-123",
                     "enrollee_verified": True, "service_covered": True,
                     "pre_auth_required": True, "pre_auth_code": "PA-001",
                     "patient_copay_amount": Decimal("250.00"),
                     "hmo_covered_amount": Decimal("1000.00"),
                     "verification_method": "manual", "expires_at": None, "notes": None},
            device_id="test-device",
        )
        assert coverage.enrollee_verified and authorization.status == "pending"
        await pay_clinical_invoice(db, tenant.id, lab.invoice_id, Decimal("250.00"), "test-device")
        assert authorization.status == "authorized"
    await engine.dispose()


@pytest.mark.asyncio
async def test_manual_transfer_keeps_clinical_service_locked_until_independent_verification():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, user, _branch, patient, encounter = await clinical_fixture(db)
        verifier = User(email=f"billing-{uuid.uuid4().hex[:8]}@example.test", password_hash="test",
                        full_name="Billing User")
        db.add(verifier)
        test = DiagnosticTest(tenant_id=tenant.id, code="MT-FBC", name="Transfer blood count",
                              specimen_type="blood", standard_price=Decimal("1250.00"))
        db.add(test)
        await db.flush()
        lab = await create_lab_order(db, tenant.id, user.id, {
            "patient_id": str(patient.id), "encounter_id": str(encounter.id),
            "test_catalog_id": str(test.id),
        }, "test-device")
        authorization = await db.scalar(select(ServiceAuthorization).where(
            ServiceAuthorization.service_type == "lab_order",
            ServiceAuthorization.service_id == lab.id,
        ))
        attempt = await submit_transfer(
            db, tenant_id=tenant.id, patient_id=patient.id, invoice_id=lab.invoice_id,
            amount=Decimal("1250.00"), bank_reference="BANK-REF-1001",
            provider="Example Bank", submitted_by=user.id, proof_url=None,
            device_id="test-device",
        )
        assert attempt.status == "submitted"
        assert attempt.submitted_reference == "BANK-REF-1001"
        assert authorization.status == "pending"
        attempt = await verify_transfer(
            db, tenant_id=tenant.id, attempt_id=attempt.id, accepted=True,
            verifier_id=verifier.id, note="Matched against bank statement", device_id="test-device",
        )
        assert attempt.status == "verified"
        assert authorization.status == "authorized"
        bank_clearing = await db.scalar(select(Account).where(
            Account.tenant_id == tenant.id, Account.code == "1020"))
        assert bank_clearing is not None
    await engine.dispose()
