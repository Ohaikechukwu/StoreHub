import base64
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.request_context import audit_actor_context
from app.core.security import load_active_actor
from app.models.sync import SyncCommand, SyncConflict, SyncDevice, SyncOutbox
from app.services.sync_authorization import authorize_sync_command
from app.services.clinical import (
    create_encounter,
    create_insurance_claim,
    create_patient,
    create_pharmacy_invoice,
    create_prescription,
    dispense_prescription,
    pay_pharmacy_invoice,
    update_insurance_claim,
)
from app.services.hospital import (
    add_nursing_note,
    admit_patient,
    create_clinical_invoice,
    create_bed,
    create_diagnostic_test,
    create_lab_order,
    create_radiology_order,
    create_ward,
    discharge_patient,
    pay_clinical_invoice,
    report_radiology,
    result_lab_order,
    update_hmo_tenant_settings,
)
from app.services.inventory import adjust_stock, post_stock_count, receive_stock, transfer_stock
from app.services.pos import create_sale, refund_sale
from app.services.purchasing import (
    add_supplier_invoice_item,
    approve_purchase_order,
    create_purchase_order,
    create_supplier_invoice_draft,
    post_supplier_invoice,
    post_supplier_invoice_for_later_receipt,
    receive_purchase_order,
    remove_supplier_invoice_item,
    update_supplier_invoice_draft,
)

MAX_ATTEMPTS = 5
logger = logging.getLogger(__name__)


class DeviceRegistrationError(ValueError):
    """Raised when a browser tries to claim a device it must not control."""


def encode_cursor(event: SyncOutbox) -> str:
    value = {"version": 2, "tenant_id": str(event.tenant_id), "sequence": event.delivery_sequence}
    return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode()


def decode_cursor(cursor: str | None) -> tuple[uuid.UUID | None, int] | None:
    if not cursor:
        return None
    try:
        value = json.loads(base64.b64decode(cursor.encode(), altchars=b"-_", validate=True).decode())
        if not isinstance(value, dict):
            raise ValueError("invalid sync cursor")
        if value.get("version") == 2:
            sequence = value["sequence"]
            if type(sequence) is not int or sequence < 0 or sequence > 9223372036854775807:
                raise ValueError("invalid sync cursor position")
            return uuid.UUID(str(value["tenant_id"])), sequence
        if "version" in value:
            raise ValueError("unsupported sync cursor version")
        datetime.fromisoformat(value["created_at"])
        uuid.UUID(value["id"])
        # Timestamp positions cannot establish which transactions were visible.
        # Replay retained history once rather than carry the old omission bug.
        return None, 0
    except (ValueError, KeyError, TypeError, UnicodeError):
        try:
            datetime.fromisoformat(cursor)
            return None, 0
        except (TypeError, ValueError) as error:
            raise ValueError("invalid sync cursor") from error


async def register_device(db: AsyncSession, tenant_id: uuid.UUID, user_id: uuid.UUID,
                          payload: dict[str, Any]) -> SyncDevice:
    device = await db.scalar(select(SyncDevice).where(
        SyncDevice.tenant_id == tenant_id, SyncDevice.device_id == payload["device_id"]))
    if device:
        if device.user_id != user_id:
            raise DeviceRegistrationError("this browser is already registered to another user")
        if not device.active:
            raise DeviceRegistrationError("this browser has been deactivated; contact an administrator")
        device.name = payload["name"]
        device.platform = payload.get("platform", device.platform)
        device.last_seen_at = datetime.now(timezone.utc)
    else:
        device = SyncDevice(tenant_id=tenant_id, user_id=user_id,
                            device_id=payload["device_id"], name=payload["name"],
                            platform=payload.get("platform", "web"),
                            last_seen_at=datetime.now(timezone.utc))
        db.add(device)
    await db.flush()
    return device


async def record_conflict(db: AsyncSession, record: SyncCommand, error: Exception) -> tuple[str, None, str]:
    """Stop on business/data conflicts instead of retrying a stale command."""
    message = str(error) or "The command could not be applied."
    record.status = "conflict"
    record.dead_lettered = False
    record.next_retry_at = None
    record.last_error = message
    record.result = {"error": message, "attempts": record.attempts}
    existing = await db.scalar(select(SyncConflict).where(
        SyncConflict.command_id == record.id, SyncConflict.status == "open"))
    if not existing:
        db.add(SyncConflict(tenant_id=record.tenant_id, command_id=record.id,
                            reason=message, status="open"))
    return "conflict", None, message


async def schedule_retry(db: AsyncSession, record: SyncCommand, message: str) -> tuple[str, None, str]:
    """Retry only infrastructure failures, with a bounded exponential backoff."""
    record.last_error = message
    record.result = {"error": message, "attempts": record.attempts}
    if record.attempts >= MAX_ATTEMPTS:
        record.status = "dead_letter"
        record.dead_lettered = True
        record.next_retry_at = None
        existing = await db.scalar(select(SyncConflict).where(
            SyncConflict.command_id == record.id, SyncConflict.status == "open"))
        if not existing:
            db.add(SyncConflict(tenant_id=record.tenant_id, command_id=record.id,
                                reason=message, status="open"))
    else:
        record.status = "retrying"
        record.dead_lettered = False
        record.next_retry_at = datetime.now(timezone.utc) + timedelta(
            seconds=min(300, 2 ** record.attempts))
    return record.status, None, message


async def process_command(db: AsyncSession, record: SyncCommand) -> tuple[str, dict[str, Any] | None, str | None]:
    if record.status in {"accepted", "failed", "conflict", "dead_letter"}:
        return record.status, record.result, record.last_error
    record.attempts += 1
    record.next_retry_at = None
    try:
        async with db.begin_nested():
            device = await db.scalar(select(SyncDevice).where(
                SyncDevice.tenant_id == record.tenant_id,
                SyncDevice.device_id == record.device_id, SyncDevice.active.is_(True),
            ).execution_options(populate_existing=True))
            if not device:
                raise ValueError("command device is no longer active or registered")
            actor = await load_active_actor(db, device.user_id, record.tenant_id)
            await authorize_sync_command(db, actor, record.command_type, record.payload)
            payload = dict(record.payload)
            if record.command_type == "sale.create":
                payload["sold_by_user_id"] = str(actor.user_id)
            actor_token = audit_actor_context.set(actor.user_id)
            try:
                result = await execute_command(db, record.tenant_id, record.command_type,
                                               payload, record.device_id)
            finally:
                audit_actor_context.reset(actor_token)
        record.status = "accepted"
        record.result = result
        record.last_error = None
        return "accepted", result, None
    except HTTPException as error:
        return await record_conflict(db, record, ValueError(str(error.detail)))
    except (KeyError, ValueError, TypeError, IntegrityError) as error:
        return await record_conflict(db, record, error)
    except (OperationalError, DBAPIError):
        return await schedule_retry(db, record, "A temporary database error occurred; the command will be retried automatically.")
    except Exception:
        logger.exception("unexpected sync command failure for %s", record.command_id)
        return await schedule_retry(db, record, "An unexpected temporary error occurred; the command will be retried automatically.")


async def list_outbox(db: AsyncSession, tenant_id: uuid.UUID, cursor: str | None,
                      limit: int = 500) -> tuple[list[SyncOutbox], str | None, bool]:
    decoded = decode_cursor(cursor)
    query = select(SyncOutbox).where(SyncOutbox.tenant_id == tenant_id)
    if decoded:
        cursor_tenant, sequence = decoded
        if cursor_tenant is not None and cursor_tenant != tenant_id:
            raise ValueError("sync cursor belongs to another tenant")
        query = query.where(SyncOutbox.delivery_sequence > sequence)
    events = list((await db.scalars(
        query.order_by(SyncOutbox.delivery_sequence).limit(limit + 1)
    )).all())
    has_more = len(events) > limit
    events = events[:limit]
    return events, encode_cursor(events[-1]) if events else cursor, has_more


async def latest_outbox_cursor(db: AsyncSession, tenant_id: uuid.UUID) -> str | None:
    """Return an opaque tenant change marker without disclosing event data."""
    event = await db.scalar(select(SyncOutbox).where(
        SyncOutbox.tenant_id == tenant_id).order_by(
        SyncOutbox.delivery_sequence.desc()).limit(1))
    return encode_cursor(event) if event else None


async def execute_command(db: AsyncSession, tenant_id: uuid.UUID, command_type: str,
                          payload: dict[str, Any], device_id: str) -> dict[str, Any]:
    if command_type in {"inventory.adjust", "inventory.receive"}:
        if command_type == "inventory.receive":
            return await receive_stock(db, tenant_id, payload, device_id)
        return await adjust_stock(db, tenant_id, payload, device_id, "sync")
    if command_type == "inventory.transfer":
        return await transfer_stock(db, tenant_id, payload, device_id)
    if command_type == "inventory.count":
        return await post_stock_count(db, tenant_id, payload, device_id)
    if command_type == "purchasing.create":
        return await create_purchase_order(db, tenant_id, payload, device_id)
    if command_type == "purchasing.approve":
        return await approve_purchase_order(db, tenant_id, uuid.UUID(str(payload["order_id"])), device_id)
    if command_type == "purchasing.receive":
        return await receive_purchase_order(
            db, tenant_id, uuid.UUID(str(payload["order_id"])), payload, device_id)
    if command_type == "purchasing.invoice_draft.create":
        order = await create_supplier_invoice_draft(db, tenant_id, payload, device_id)
        return {"purchase_order_id": str(order.id), "order_number": order.order_number,
                "status": order.status, "supplier_invoice_number": order.supplier_invoice_number}
    if command_type == "purchasing.invoice_draft.update":
        order = await update_supplier_invoice_draft(
            db, tenant_id, uuid.UUID(str(payload["order_id"])), payload, device_id)
        return {"purchase_order_id": str(order.id), "status": order.status}
    if command_type == "purchasing.invoice_draft.add_line":
        order = await add_supplier_invoice_item(
            db, tenant_id, uuid.UUID(str(payload["order_id"])), payload, device_id)
        return {"purchase_order_id": str(order.id), "status": order.status}
    if command_type == "purchasing.invoice_draft.remove_line":
        order = await remove_supplier_invoice_item(
            db, tenant_id, uuid.UUID(str(payload["order_id"])),
            uuid.UUID(str(payload["line_id"])), device_id)
        return {"purchase_order_id": str(order.id), "status": order.status}
    if command_type == "purchasing.invoice_draft.post":
        return await post_supplier_invoice(db, tenant_id, uuid.UUID(str(payload["order_id"])), device_id)
    if command_type == "purchasing.invoice_draft.post_for_receipt":
        return await post_supplier_invoice_for_later_receipt(
            db, tenant_id, uuid.UUID(str(payload["order_id"])), device_id)
    if command_type == "clinical.patient.create":
        patient = await create_patient(db, tenant_id, payload, device_id)
        return {"patient_id": str(patient.id), "patient_number": patient.patient_number}
    if command_type == "clinical.encounter.create":
        encounter = await create_encounter(
            db, tenant_id, uuid.UUID(str(payload["provider_id"])), payload, device_id)
        return {"encounter_id": str(encounter.id), "patient_id": str(encounter.patient_id)}
    if command_type == "clinical.prescription.create":
        prescription = await create_prescription(
            db, tenant_id, uuid.UUID(str(payload["prescriber_id"])), payload, device_id)
        return {"prescription_id": str(prescription.id), "patient_id": str(prescription.patient_id)}
    if command_type == "clinical.dispense.create":
        dispense = await dispense_prescription(
            db, tenant_id, uuid.UUID(str(payload["dispenser_id"])), payload, device_id)
        return {"dispense_id": str(dispense.id), "prescription_id": str(dispense.prescription_id)}
    if command_type == "clinical.insurance_claim.create":
        claim = await create_insurance_claim(db, tenant_id, payload, device_id)
        return {"claim_id": str(claim.id), "status": claim.status}
    if command_type == "clinical.insurance_claim.update":
        claim = await update_insurance_claim(
            db, tenant_id, uuid.UUID(str(payload["claim_id"])), payload["status"],
            payload.get("notes"), device_id,
            approved_amount=Decimal(str(payload["approved_amount"])) if payload.get("approved_amount") else None,
            settled_amount=Decimal(str(payload["settled_amount"])) if payload.get("settled_amount") else None,
            remittance_reference=payload.get("remittance_reference"))
        return {"claim_id": str(claim.id), "status": claim.status}
    if command_type == "clinical.pharmacy_invoice.create":
        invoice = await create_pharmacy_invoice(db, tenant_id, payload, device_id)
        return {"invoice_id": str(invoice.id), "status": invoice.status}
    if command_type == "clinical.pharmacy_invoice.pay":
        invoice = await pay_pharmacy_invoice(
            db, tenant_id, uuid.UUID(str(payload["invoice_id"])), Decimal(str(payload["amount"])),
            device_id, payment_journal_id=payload.get("payment_journal_id"))
        return {"invoice_id": str(invoice.id), "status": invoice.status,
                "paid_amount": str(invoice.paid_amount)}
    if command_type == "hospital.admission.create":
        admission = await admit_patient(
            db, tenant_id, uuid.UUID(str(payload["admitted_by"])), payload, device_id)
        return {"admission_id": str(admission.id), "status": admission.status}
    if command_type == "hospital.ward.create":
        ward = await create_ward(db, tenant_id, payload, device_id)
        return {"ward_id": str(ward.id), "branch_id": str(ward.branch_id), "name": ward.name}
    if command_type == "hospital.bed.create":
        bed = await create_bed(db, tenant_id, payload, device_id)
        return {"bed_id": str(bed.id), "ward_id": str(bed.ward_id), "bed_number": bed.bed_number}
    if command_type == "hospital.lab_catalog.create":
        test = await create_diagnostic_test(db, tenant_id, payload, device_id)
        return {"test_id": str(test.id), "code": test.code, "name": test.name}
    if command_type == "hospital.admission.discharge":
        admission = await discharge_patient(
            db, tenant_id, uuid.UUID(str(payload["admission_id"])), payload.get("notes"), device_id)
        return {"admission_id": str(admission.id), "status": admission.status}
    if command_type == "hospital.nursing_note.create":
        note = await add_nursing_note(
            db, tenant_id, uuid.UUID(str(payload["nurse_id"])), payload, device_id)
        return {"nursing_note_id": str(note.id),
                "admission_id": str(note.admission_id) if note.admission_id else None}
    if command_type == "hospital.lab_order.create":
        order = await create_lab_order(
            db, tenant_id, uuid.UUID(str(payload["ordered_by"])), payload, device_id)
        return {"lab_order_id": str(order.id), "status": order.status,
                "invoice_id": str(order.invoice_id) if order.invoice_id else None}
    if command_type == "hospital.lab_order.result":
        order = await result_lab_order(
            db, tenant_id, uuid.UUID(str(payload["result_by"])),
            uuid.UUID(str(payload["lab_order_id"])), payload["result"], device_id)
        return {"lab_order_id": str(order.id), "status": order.status}
    if command_type == "hospital.radiology_order.create":
        order = await create_radiology_order(
            db, tenant_id, uuid.UUID(str(payload["ordered_by"])), payload, device_id)
        return {"radiology_order_id": str(order.id), "status": order.status,
                "invoice_id": str(order.invoice_id) if order.invoice_id else None}
    if command_type == "hospital.radiology_order.report":
        order = await report_radiology(
            db, tenant_id, uuid.UUID(str(payload["performed_by"])),
            uuid.UUID(str(payload["radiology_order_id"])), payload["report"], device_id)
        return {"radiology_order_id": str(order.id), "status": order.status}
    if command_type == "hospital.clinical_invoice.create":
        invoice = await create_clinical_invoice(db, tenant_id, payload, device_id)
        return {"invoice_id": str(invoice.id), "status": invoice.status}
    if command_type == "hospital.clinical_invoice.pay":
        invoice = await pay_clinical_invoice(
            db, tenant_id, uuid.UUID(str(payload["invoice_id"])), Decimal(str(payload["amount"])),
            device_id, payment_journal_id=payload.get("payment_journal_id"))
        return {"invoice_id": str(invoice.id), "status": invoice.status,
                "paid_amount": str(invoice.paid_amount)}
    if command_type == "hospital.hmo_settings.update":
        settings = await update_hmo_tenant_settings(db, tenant_id, payload, device_id)
        return settings.model_dump(mode="json")
    if command_type == "sale.create":
        return await create_sale(db, tenant_id, payload, device_id)
    if command_type == "sale.refund":
        return await refund_sale(db, tenant_id, uuid.UUID(str(payload["sale_id"])), payload, device_id)
    raise ValueError(f"unsupported command type: {command_type}")


__all__ = ["DeviceRegistrationError", "execute_command", "latest_outbox_cursor", "list_outbox", "process_command", "register_device"]
