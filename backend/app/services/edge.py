"""Helpers shared by the cloud edge-sync endpoints."""

import hashlib
import secrets
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize, has_permission
from app.core.request_context import set_audit_actor
from app.core.security import CurrentActor
from app.db.session import get_db
from app.models.catalog import Product
from app.models.clinical import (
    Encounter,
    InsuranceClaim,
    PharmacyInvoice,
    Prescription,
    PrescriptionLine,
)
from app.models.edge import StoreNode
from app.models.hospital import Admission, Bed, ClinicalInvoice, LabOrder, RadiologyOrder, Ward
from app.models.purchasing import PurchaseOrder
from app.models.sales import CashSession, Sale
from app.models.user import TenantMembership, User
from app.services.hospital import clinical_invoice_branch_ids
from app.services.pos import close_cash_session, open_cash_session
from app.services.sync import execute_command


def new_node_secret() -> str:
    """Create a high-entropy secret shown only at node enrollment."""
    return secrets.token_urlsafe(32)


def hash_node_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def payload_hash(payload: dict) -> str:
    import json

    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sign_release_payload(payload: dict, node_secret: str) -> str:
    """HMAC over the canonical release descriptor, keyed by the node secret.

    The agent holds the same secret and verifies before staging, so a tampered
    or injected release message (wrong digest, replayed descriptor, malicious
    image_ref) is rejected on the node even if the exchange channel itself is
    fooled. The key material never crosses the wire.
    """
    import hashlib
    import hmac as hmac_module
    import json

    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hmac_module.new(node_secret.encode("utf-8"), canonical.encode("utf-8"),
                           hashlib.sha256).hexdigest()


def verify_release_signature(payload: dict, signature: str, node_secret: str) -> bool:
    expected = sign_release_payload(payload, node_secret)
    return secrets.compare_digest(expected, str(signature or ""))


async def current_store_node(
    node_key: Annotated[str, Header(alias="X-Store-Node-ID")],
    node_secret: Annotated[str, Header(alias="X-Store-Node-Secret")],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> StoreNode:
    node = await db.scalar(select(StoreNode).where(StoreNode.node_key == node_key))
    supplied_hash = hash_node_secret(node_secret)
    if not node or not node.active or not secrets.compare_digest(node.secret_hash, supplied_hash):
        raise HTTPException(401, "invalid or inactive store node credentials")
    node.last_seen_at = datetime.now(timezone.utc)
    return node


def command_branch_ids(command_type: str, payload: dict) -> list[str]:
    if command_type == "inventory.transfer":
        return [str(payload.get("source_branch_id")), str(payload.get("destination_branch_id"))]
    if command_type in {
        "cash_session.open", "inventory.receive", "inventory.count", "sale.create",
        "purchasing.create", "purchasing.invoice_draft.create", "clinical.patient.create", "clinical.encounter.create",
        "hospital.ward.create",
        "clinical.dispense.create",
    }:
        return [str(payload.get("branch_id"))]
    return []


def edge_datetime(value: object) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


async def edge_actor(db: AsyncSession, node: StoreNode, actor_user_id: str) -> CurrentActor:
    try:
        user_id = uuid.UUID(actor_user_id)
    except ValueError as error:
        raise ValueError("edge command has an invalid actor") from error
    user = await db.get(User, user_id)
    membership = await db.scalar(select(TenantMembership).where(
        TenantMembership.tenant_id == node.tenant_id, TenantMembership.user_id == user_id,
        TenantMembership.active.is_(True)))
    if not user or not user.active or not membership:
        raise ValueError("edge command actor no longer has an active tenant membership")
    node_branches = {uuid.UUID(value) for value in (node.branch_ids or [])}
    membership_branches = {uuid.UUID(value) for value in (membership.branch_ids or [])}
    scoped_branches = node_branches & membership_branches if membership_branches else node_branches
    return CurrentActor(user_id=user.id, tenant_id=node.tenant_id, role=membership.role,
                        branch_ids=scoped_branches, attributes=user.attributes or {},
                        membership_attributes=membership.attributes or {})


async def apply_edge_command(db: AsyncSession, node: StoreNode, command_type: str,
                             envelope: dict) -> dict:
    """Validate and apply one store-local command at the cloud boundary."""
    payload = envelope.get("command")
    actor_user_id = envelope.get("actor_user_id")
    if not isinstance(payload, dict) or not isinstance(actor_user_id, str):
        raise ValueError("edge command envelope is malformed")
    declared_branches = command_branch_ids(command_type, payload)
    if command_type == "hospital.hmo_settings.update":
        branch_scope = envelope.get("branch_ids")
        declared_branches = [str(branch_id) for branch_id in branch_scope] if isinstance(branch_scope, list) else []
    if command_type == "hospital.lab_catalog.create":
        branch_scope = envelope.get("branch_ids")
        declared_branches = [str(branch_id) for branch_id in branch_scope] if isinstance(branch_scope, list) else []
    if not declared_branches or any(branch == "None" for branch in declared_branches):
        if command_type == "cash_session.close":
            session = await db.get(CashSession, uuid.UUID(str(payload.get("cash_session_id"))))
            declared_branches = [str(session.branch_id)] if session else []
        elif command_type == "sale.refund":
            sale = await db.get(Sale, uuid.UUID(str(payload.get("sale_id"))))
            declared_branches = [str(sale.branch_id)] if sale else []
        elif command_type in {
            "purchasing.approve", "purchasing.receive", "purchasing.invoice_draft.update",
            "purchasing.invoice_draft.add_line", "purchasing.invoice_draft.remove_line",
            "purchasing.invoice_draft.post", "purchasing.invoice_draft.post_for_receipt",
        }:
            order = await db.get(PurchaseOrder, uuid.UUID(str(payload.get("order_id"))))
            declared_branches = [str(order.branch_id)] if order else []
        elif command_type == "clinical.prescription.create":
            encounter = await db.get(Encounter, uuid.UUID(str(payload.get("encounter_id"))))
            declared_branches = [str(encounter.branch_id)] if encounter and encounter.branch_id else []
        elif command_type == "clinical.insurance_claim.create":
            prescription = await db.get(Prescription, uuid.UUID(str(payload.get("prescription_id"))))
            encounter = await db.get(Encounter, prescription.encounter_id) if prescription and prescription.encounter_id else None
            declared_branches = [str(encounter.branch_id)] if encounter and encounter.branch_id else []
        elif command_type == "clinical.insurance_claim.update":
            claim = await db.get(InsuranceClaim, uuid.UUID(str(payload.get("claim_id"))))
            prescription = await db.get(Prescription, claim.prescription_id) if claim and claim.prescription_id else None
            encounter = await db.get(Encounter, prescription.encounter_id) if prescription and prescription.encounter_id else None
            declared_branches = [str(encounter.branch_id)] if encounter and encounter.branch_id else []
        elif command_type == "clinical.pharmacy_invoice.create":
            prescription = await db.get(Prescription, uuid.UUID(str(payload.get("prescription_id"))))
            encounter = await db.get(Encounter, prescription.encounter_id) if prescription and prescription.encounter_id else None
            declared_branches = [str(encounter.branch_id)] if encounter and encounter.branch_id else []
        elif command_type == "clinical.pharmacy_invoice.pay":
            invoice = await db.get(PharmacyInvoice, uuid.UUID(str(payload.get("invoice_id"))))
            prescription = await db.get(Prescription, invoice.prescription_id) if invoice and invoice.prescription_id else None
            encounter = await db.get(Encounter, prescription.encounter_id) if prescription and prescription.encounter_id else None
            declared_branches = [str(encounter.branch_id)] if encounter and encounter.branch_id else []
        elif command_type == "hospital.admission.create":
            bed = await db.get(Bed, uuid.UUID(str(payload.get("bed_id"))))
            ward = await db.get(Ward, bed.ward_id) if bed else None
            declared_branches = [str(ward.branch_id)] if ward and ward.tenant_id == node.tenant_id else []
        elif command_type == "hospital.bed.create":
            ward = await db.get(Ward, uuid.UUID(str(payload.get("ward_id"))))
            declared_branches = [str(ward.branch_id)] if ward and ward.tenant_id == node.tenant_id else []
        elif command_type in {"hospital.admission.discharge", "hospital.nursing_note.create"}:
            admission = await db.get(Admission, uuid.UUID(str(payload.get("admission_id"))))
            bed = await db.get(Bed, admission.bed_id) if admission else None
            ward = await db.get(Ward, bed.ward_id) if bed else None
            declared_branches = [str(ward.branch_id)] if ward and ward.tenant_id == node.tenant_id else []
        elif command_type == "hospital.lab_order.create":
            encounter = await db.get(Encounter, uuid.UUID(str(payload.get("encounter_id"))))
            declared_branches = [str(encounter.branch_id)] if encounter and encounter.tenant_id == node.tenant_id and encounter.branch_id else []
        elif command_type == "hospital.lab_order.result":
            order = await db.get(LabOrder, uuid.UUID(str(payload.get("lab_order_id"))))
            encounter = await db.get(Encounter, order.encounter_id) if order and order.encounter_id else None
            declared_branches = [str(encounter.branch_id)] if encounter and encounter.tenant_id == node.tenant_id and encounter.branch_id else []
        elif command_type == "hospital.radiology_order.create":
            encounter = await db.get(Encounter, uuid.UUID(str(payload.get("encounter_id"))))
            declared_branches = [str(encounter.branch_id)] if encounter and encounter.tenant_id == node.tenant_id and encounter.branch_id else []
        elif command_type == "hospital.radiology_order.report":
            order = await db.get(RadiologyOrder, uuid.UUID(str(payload.get("radiology_order_id"))))
            encounter = await db.get(Encounter, order.encounter_id) if order and order.encounter_id else None
            declared_branches = [str(encounter.branch_id)] if encounter and encounter.tenant_id == node.tenant_id and encounter.branch_id else []
        elif command_type == "hospital.clinical_invoice.create":
            declared_branches = await clinical_invoice_branch_ids(
                db, node.tenant_id,
                uuid.UUID(str(payload["encounter_id"])) if payload.get("encounter_id") else None,
                uuid.UUID(str(payload["admission_id"])) if payload.get("admission_id") else None)
        elif command_type == "hospital.clinical_invoice.pay":
            invoice = await db.get(ClinicalInvoice, uuid.UUID(str(payload.get("invoice_id"))))
            declared_branches = await clinical_invoice_branch_ids(
                db, node.tenant_id, invoice.encounter_id if invoice else None,
                invoice.admission_id if invoice else None)
        if not declared_branches:
            raise ValueError("edge command does not identify an assigned branch")
    if not set(declared_branches).issubset(set(node.branch_ids or [])):
        raise ValueError("edge command is outside this store node's assigned branches")
    actor = await edge_actor(db, node, actor_user_id)
    if actor.branch_ids and not {uuid.UUID(branch) for branch in declared_branches}.issubset(actor.branch_ids):
        raise ValueError("edge command actor is outside the assigned branch scope")
    permission_map = {
        "cash_session.open": "cash_sessions.open", "cash_session.close": "cash_sessions.close",
        "inventory.receive": "inventory.receive", "inventory.transfer": "inventory.adjust",
        "inventory.count": "inventory.adjust", "sale.create": "sales.create",
        "sale.refund": "sales.refund",
        "purchasing.create": "purchasing.create", "purchasing.approve": "purchasing.approve",
        "purchasing.receive": "purchasing.receive",
        "purchasing.invoice_draft.create": "purchasing.create",
        "purchasing.invoice_draft.update": "purchasing.create",
        "purchasing.invoice_draft.add_line": "purchasing.create",
        "purchasing.invoice_draft.remove_line": "purchasing.create",
        "purchasing.invoice_draft.post": "purchasing.approve",
        "purchasing.invoice_draft.post_for_receipt": "purchasing.approve",
        "clinical.patient.create": "hospital.patients.create",
        "clinical.encounter.create": "hospital.encounters.manage",
        "clinical.prescription.create": "pharmacy.prescriptions.create",
        "clinical.dispense.create": "pharmacy.dispense",
        "clinical.insurance_claim.create": "pharmacy.insurance.manage",
        "clinical.insurance_claim.update": "pharmacy.insurance.manage",
        "clinical.pharmacy_invoice.create": "pharmacy.billing.post",
        "clinical.pharmacy_invoice.pay": "pharmacy.billing.post",
        "hospital.admission.create": "hospital.admissions.manage",
        "hospital.ward.create": "hospital.wards.manage",
        "hospital.bed.create": "hospital.wards.manage",
        "hospital.admission.discharge": "hospital.admissions.manage",
        "hospital.nursing_note.create": "hospital.nursing.document",
        "hospital.lab_order.create": "hospital.lab.order",
        "hospital.lab_order.result": "hospital.lab.perform",
        "hospital.radiology_order.create": "hospital.radiology.order",
        "hospital.radiology_order.report": "hospital.radiology.perform",
        "hospital.clinical_invoice.create": "hospital.billing.post",
        "hospital.clinical_invoice.pay": "hospital.billing.post",
        "hospital.hmo_settings.update": "hospital.billing.approve",
        "hospital.lab_catalog.create": "hospital.lab.catalog.manage",
    }
    permission = permission_map.get(command_type)
    if not permission:
        raise ValueError(f"unsupported edge command type: {command_type}")
    await authorize(db, actor, permission, request=payload)
    if command_type == "clinical.dispense.create":
        prescription_lines = (await db.scalars(select(PrescriptionLine).where(
            PrescriptionLine.prescription_id == uuid.UUID(str(payload["prescription_id"]))))).all()
        product_ids = [line.product_id for line in prescription_lines]
        controlled = await db.scalar(select(Product).where(
            Product.id.in_(product_ids), Product.tenant_id == node.tenant_id,
            Product.controlled.is_(True))) if product_ids else None
        if controlled:
            await authorize(db, actor, "pharmacy.dispense.controlled", request=payload)
            await authorize(db, actor, "pharmacy.dispense.approve", request=payload)
    if (command_type == "purchasing.invoice_draft.add_line" and not payload.get("product_id")):
        await authorize(db, actor, "catalog.product.create", request=payload)
    if (command_type in {"purchasing.invoice_draft.post", "purchasing.invoice_draft.post_for_receipt"}
            and not await has_permission(db, actor, "purchasing.invoice.post")):
        raise ValueError("only an administrator can post a supplier invoice")
    if command_type == "purchasing.invoice_draft.post":
        await authorize(db, actor, "purchasing.receive", request=payload)
    if command_type == "sale.create":
        if payload.get("discount", 0):
            await authorize(db, actor, "sales.discount", request=payload)
        raw_lines = payload.get("lines", [])
        priced_lines = [line for line in raw_lines if isinstance(line, dict) and line.get("unit_price") is not None]
        if priced_lines:
            product_ids = [uuid.UUID(str(line["product_id"])) for line in priced_lines]
            requested_prices = {uuid.UUID(str(line["product_id"])): Decimal(str(line["unit_price"]))
                                for line in priced_lines}
            products = (await db.scalars(select(Product).where(
                Product.tenant_id == node.tenant_id, Product.id.in_(product_ids)))).all()
            if any(product.selling_price != requested_prices.get(product.id) for product in products):
                await authorize(db, actor, "sales.price_override", request=payload)
    if command_type == "clinical.encounter.create":
        payload["provider_id"] = str(actor.user_id)
    elif command_type == "clinical.prescription.create":
        payload["prescriber_id"] = str(actor.user_id)
    elif command_type == "clinical.dispense.create":
        payload["dispenser_id"] = str(actor.user_id)
    elif command_type == "hospital.admission.create":
        payload["admitted_by"] = str(actor.user_id)
    elif command_type == "hospital.nursing_note.create":
        payload["nurse_id"] = str(actor.user_id)
    elif command_type == "hospital.lab_order.create":
        payload["ordered_by"] = str(actor.user_id)
    elif command_type == "hospital.lab_order.result":
        payload["result_by"] = str(actor.user_id)
    elif command_type == "hospital.radiology_order.create":
        payload["ordered_by"] = str(actor.user_id)
    elif command_type == "hospital.radiology_order.report":
        payload["performed_by"] = str(actor.user_id)
    set_audit_actor(actor.user_id)
    if command_type == "cash_session.open":
        return await open_cash_session(
            db, node.tenant_id, uuid.UUID(str(payload["branch_id"])),
            uuid.UUID(str(payload["cash_point_id"])), actor.user_id,
            Decimal(str(payload["opening_cash"])), node.node_key,
            work_period_started_at=edge_datetime(payload.get("work_period_started_at")),
            work_period_ends_at=edge_datetime(payload.get("work_period_ends_at")),
            session_id=uuid.UUID(str(payload["cash_session_id"])),
            session_number=payload.get("session_number"),
        )
    if command_type == "cash_session.close":
        return await close_cash_session(
            db, node.tenant_id, uuid.UUID(str(payload["cash_session_id"])), actor.user_id,
            Decimal(str(payload["closing_cash"])), payload.get("notes"), node.node_key,
        )
    return await execute_command(db, node.tenant_id, command_type, payload, node.node_key)
