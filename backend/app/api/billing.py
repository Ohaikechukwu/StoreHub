import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import authorize
from app.core.config import settings
from app.core.security import CurrentActor, current_actor, require_platform_super_admin
from app.db.session import get_db
from app.models.licensing import (
    AdminSystemLicense,
    LicensePayment,
    LicensePlan,
    TenantModuleLicense,
)
from app.models.organization import Tenant
from app.models.sales import CashPoint
from app.models.user import User
from app.schemas.billing import LicenseCheckoutCreate, LicensePaymentStatus
from app.services.audit import audit

router = APIRouter(prefix="/billing", tags=["annual licensing and billing"])


def annual_expiry() -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=365)


def callback_url(base: str, reference: str, stripe: bool = False) -> str:
    parts = urlsplit(base)
    query = dict(parse_qsl(parts.query))
    query["license_payment"] = reference
    if stripe:
        query["session_id"] = "{CHECKOUT_SESSION_ID}"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))


def plan_response(plan: LicensePlan) -> dict:
    return {"id": str(plan.id), "name": plan.name, "description": plan.description,
            "company_limit": plan.company_limit, "cash_point_limit": plan.cash_point_limit,
            "modules": plan.modules or [],
            "amount": plan.amount, "currency": plan.currency,
            "branding_available": plan.branding_available,
            "branding_addon_amount": plan.branding_addon_amount,
            "billing_period_days": 365}


async def activate_payment(db: AsyncSession, payment: LicensePayment) -> None:
    """Apply a paid entitlement once. Webhook retries are safely idempotent."""
    if payment.status == "completed":
        return
    expiry = annual_expiry()
    action = "billing.plan_activated" if payment.license_kind == "plan" else "billing.license_activated"
    if payment.license_kind in {"system", "plan"} and int(payment.payload.get("company_limit", 0)):
        limit = int(payment.payload["company_limit"])
        record = await db.scalar(select(AdminSystemLicense).where(
            AdminSystemLicense.user_id == payment.user_id))
        if record:
            record.company_limit, record.expires_at, record.active = limit, expiry, True
        else:
            db.add(AdminSystemLicense(user_id=payment.user_id, company_limit=limit, expires_at=expiry))
        action = "billing.system_license_activated"
    if payment.license_kind == "plan" and payment.tenant_id:
        tenant = await db.get(Tenant, payment.tenant_id)
        plan_id = payment.payload.get("plan_id")
        plan = await db.get(LicensePlan, uuid.UUID(str(plan_id))) if plan_id else None
        if tenant and plan:
            configured_points = await db.scalar(select(func.count(CashPoint.id)).where(
                CashPoint.tenant_id == tenant.id, CashPoint.active.is_(True)))
            over_limit = plan.cash_point_limit < int(configured_points or 0)
            if over_limit:
                # Money has already moved when this runs (webhook/verify path),
                # so raising would strand a paid customer in a webhook retry
                # loop. Grandfather the entitlement at the configured count:
                # the checkout-time check is the real gate, so reaching here
                # means terminals were provisioned between checkout and
                # payment — a support matter, not a payment failure.
                await audit(db, payment.tenant_id, "billing.plan_grandfathered_over_limit",
                            "license_payment", str(payment.id), {
                                "reference": payment.reference,
                                "plan_cash_point_limit": plan.cash_point_limit,
                                "configured_points": int(configured_points or 0),
                            }, str(payment.user_id))
            tenant.license_plan_id = plan.id
            tenant.license_plan_expires_at = expiry
            tenant.cash_point_limit = plan.cash_point_limit
            tenant.branding_licensed = bool(payment.payload.get("branding_enabled", False))
            tenant.branding_license_expires_at = expiry if tenant.branding_licensed else None
    if payment.license_kind == "plan" or (
        payment.license_kind == "module" and payment.payload.get("modules")
    ):
        if not payment.tenant_id:
            raise ValueError("module payment is missing a tenant")
        modules = payment.payload["modules"]
        existing = {license.module: license for license in (await db.scalars(select(TenantModuleLicense).where(
            TenantModuleLicense.tenant_id == payment.tenant_id))).all()}
        for module in modules:
            if module in existing:
                existing[module].active, existing[module].expires_at = True, expiry
            else:
                db.add(TenantModuleLicense(tenant_id=payment.tenant_id, module=module, expires_at=expiry))
        # A base plan is a complete entitlement.  A module add-on remains
        # additive, but switching plans removes modules the new plan omits.
        if payment.license_kind == "plan":
            for module, record in existing.items():
                if module not in modules:
                    record.active = False
        tenant = await db.get(Tenant, payment.tenant_id)
        if tenant:
            tenant.licensed_modules = (list(modules) if payment.license_kind == "plan"
                                       else sorted(set(tenant.licensed_modules or []) | set(modules)))
        action = "billing.module_license_activated" if payment.license_kind == "module" else "billing.plan_activated"
    payment.status = "completed"
    await audit(db, payment.tenant_id, action, "license_payment", str(payment.id), {
        "reference": payment.reference, "expires_at": expiry.isoformat(), "license_kind": payment.license_kind,
        "payload": payment.payload,
    }, str(payment.user_id))


async def start_paystack_checkout(payment: LicensePayment, email: str, description: str) -> str:
    if not settings.paystack_secret_key:
        raise HTTPException(503, "Paystack is not configured")
    body = {
        "email": email, "amount": str(payment.amount), "currency": payment.currency,
        "reference": payment.reference, "callback_url": callback_url(settings.license_payment_success_url, payment.reference),
        "metadata": json.dumps({"license_payment_reference": payment.reference, "description": description}),
    }
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post("https://api.paystack.co/transaction/initialize", json=body, headers={
                "Authorization": f"Bearer {settings.paystack_secret_key}"})
        result = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise HTTPException(502, "could not create the Paystack checkout") from error
    if not response.is_success or not result.get("status") or not result.get("data", {}).get("authorization_url"):
        raise HTTPException(502, "Paystack rejected the checkout request")
    return result["data"]["authorization_url"]


async def start_stripe_checkout(payment: LicensePayment, email: str, description: str) -> str:
    if not settings.stripe_secret_key:
        raise HTTPException(503, "Stripe is not configured")
    form = {
        "mode": "payment", "customer_email": email,
        "success_url": callback_url(settings.license_payment_success_url, payment.reference, stripe=True),
        "cancel_url": callback_url(settings.license_payment_cancel_url, payment.reference),
        "client_reference_id": payment.reference,
        "metadata[license_payment_reference]": payment.reference,
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": payment.currency.lower(),
        "line_items[0][price_data][unit_amount]": str(payment.amount),
        "line_items[0][price_data][product_data][name]": description,
    }
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post("https://api.stripe.com/v1/checkout/sessions", data=form,
                                         auth=(settings.stripe_secret_key, ""))
        result = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise HTTPException(502, "could not create the Stripe checkout") from error
    if not response.is_success or not result.get("url"):
        raise HTTPException(502, "Stripe rejected the checkout request")
    return result["url"]


@router.get("/plans")
async def plans(db: AsyncSession = Depends(get_db)):
    rows = (await db.scalars(select(LicensePlan).where(LicensePlan.active.is_(True)).order_by(
        LicensePlan.sort_order, LicensePlan.amount, LicensePlan.name))).all()
    return [plan_response(plan) for plan in rows]


@router.get("/providers")
async def payment_providers():
    """Expose gateway availability without ever exposing gateway credentials."""
    return [
        {"id": "paystack", "available": bool(settings.paystack_secret_key)},
        {"id": "stripe", "available": bool(settings.stripe_secret_key)},
    ]


@router.post("/checkout")
async def create_checkout(data: LicenseCheckoutCreate, actor: CurrentActor = Depends(current_actor),
                          db: AsyncSession = Depends(get_db)):
    await authorize(db, actor, "billing.purchase")
    try:
        plan_id = uuid.UUID(data.plan_id)
    except ValueError as error:
        raise HTTPException(422, "invalid pricing plan") from error
    plan = await db.get(LicensePlan, plan_id)
    if not plan or not plan.active:
        raise HTTPException(404, "pricing plan is not available")
    if data.branding_enabled and not plan.branding_available:
        raise HTTPException(422, "branding is not available with this pricing plan")
    user = await db.get(User, actor.user_id)
    tenant_id = actor.tenant_id
    if tenant_id:
        configured_points = await db.scalar(select(func.count(CashPoint.id)).where(
            CashPoint.tenant_id == tenant_id, CashPoint.active.is_(True)))
        if plan.cash_point_limit < int(configured_points or 0):
            raise HTTPException(
                422,
                f"{plan.name} includes {plan.cash_point_limit} POS terminals, but your company has "
                f"{int(configured_points or 0)} active terminals",
            )
    reference = f"lic-{uuid.uuid4().hex}"
    branding_amount = plan.branding_addon_amount if data.branding_enabled else 0
    payload = {"plan_id": str(plan.id), "plan_name": plan.name,
               "company_limit": plan.company_limit, "cash_point_limit": plan.cash_point_limit,
               "modules": list(plan.modules or []), "branding_enabled": data.branding_enabled,
               "branding_addon_amount": branding_amount}
    payment = LicensePayment(user_id=actor.user_id, tenant_id=tenant_id, provider=data.provider,
                             reference=reference, license_kind="plan", payload=payload,
                             amount=plan.amount + branding_amount, currency=plan.currency)
    db.add(payment)
    await db.flush()
    if data.provider == "paystack":
        url = await start_paystack_checkout(payment, user.email, plan.name + (" + Branding" if data.branding_enabled else ""))
    else:
        url = await start_stripe_checkout(payment, user.email, plan.name + (" + Branding" if data.branding_enabled else ""))
    await db.commit()
    return {"reference": payment.reference, "checkout_url": url, "amount": payment.amount,
            "currency": payment.currency, "billing_period_days": 365}


@router.get("/payments/{reference}", response_model=LicensePaymentStatus)
async def payment_status(reference: str, actor: CurrentActor = Depends(current_actor),
                         db: AsyncSession = Depends(get_db)):
    payment = await db.scalar(select(LicensePayment).where(
        LicensePayment.reference == reference, LicensePayment.user_id == actor.user_id))
    if not payment:
        raise HTTPException(404, "payment not found")
    return payment


async def complete_reference(db: AsyncSession, reference: str, provider: str, amount: int | None = None,
                             currency: str | None = None,
                             provider_transaction: dict | None = None) -> LicensePayment:
    payment = await db.scalar(select(LicensePayment).where(
        LicensePayment.reference == reference, LicensePayment.provider == provider))
    if not payment:
        raise HTTPException(404, "payment reference not found")
    if amount is not None:
        try:
            received_amount = int(amount)
        except (TypeError, ValueError) as error:
            raise HTTPException(400, "payment amount is invalid") from error
        if payment.amount != received_amount:
            raise HTTPException(400, "payment amount does not match")
    if currency is not None and payment.currency.upper() != currency.upper():
        raise HTTPException(400, "payment currency does not match")
    if provider_transaction:
        # Retain only the provider facts useful for reconciliation. Card and
        # customer data must remain at the payment provider.
        payload = dict(payment.payload or {})
        payload["provider_transaction"] = {
            key: value for key, value in provider_transaction.items()
            if key in {"id", "paid_at", "channel"} and value is not None
        }
        payment.payload = payload
    await activate_payment(db, payment)
    await db.commit()
    return payment


def paystack_transaction_facts(transaction: dict) -> dict:
    """Return a minimal, non-sensitive Paystack transaction audit snapshot."""
    return {
        "id": str(transaction.get("id")) if transaction.get("id") is not None else None,
        "paid_at": transaction.get("paid_at"),
        "channel": transaction.get("channel"),
    }


@router.post("/payments/{reference}/verify", response_model=LicensePaymentStatus)
async def verify_license_payment(
    reference: str,
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Reconcile a pending Paystack checkout without trusting a browser return.

    This is deliberately a platform-super-admin action. It asks Paystack for
    the transaction, validates the amount and currency again, and only then
    applies the licence entitlement.
    """
    payment = await db.scalar(select(LicensePayment).where(LicensePayment.reference == reference))
    if not payment:
        raise HTTPException(404, "payment reference not found")
    if payment.provider != "paystack":
        raise HTTPException(422, "only Paystack payments can be verified here")
    if payment.status == "completed":
        return payment
    if not settings.paystack_secret_key:
        raise HTTPException(503, "Paystack is not configured")
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(
                f"https://api.paystack.co/transaction/verify/{quote(reference, safe='')}",
                headers={"Authorization": f"Bearer {settings.paystack_secret_key}"},
            )
        result = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise HTTPException(502, "could not verify the Paystack payment") from error
    transaction = result.get("data") or {}
    if (not response.is_success or not result.get("status")
            or transaction.get("status") != "success"
            or str(transaction.get("reference", "")) != payment.reference):
        raise HTTPException(422, "Paystack has not confirmed this payment as successful")
    payment = await complete_reference(
        db,
        payment.reference,
        "paystack",
        transaction.get("amount"),
        transaction.get("currency"),
        paystack_transaction_facts(transaction),
    )
    return payment


@router.post("/webhooks/paystack", status_code=200)
async def paystack_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    raw = await request.body()
    signature = request.headers.get("x-paystack-signature", "")
    # Paystack signs webhooks with the account secret key. Unlike Stripe, it
    # does not issue a separate endpoint signing secret. A stale value in the
    # old PAYSTACK_WEBHOOK_SECRET setting must therefore never override it.
    secret = settings.paystack_secret_key
    expected = hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest() if secret else ""
    if not secret or not hmac.compare_digest(expected, signature):
        raise HTTPException(400, "invalid Paystack webhook signature")
    event = json.loads(raw)
    transaction = event.get("data") or {}
    if event.get("event") == "charge.success" and transaction.get("status") == "success":
        await complete_reference(db, str(transaction.get("reference", "")), "paystack",
                                 transaction.get("amount"), transaction.get("currency"),
                                 paystack_transaction_facts(transaction))
    return {"received": True}


@router.post("/webhooks/stripe", status_code=200)
async def stripe_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    raw = await request.body()
    header = request.headers.get("stripe-signature", "")
    timestamp, signatures = None, []
    for item in header.split(","):
        key, _, value = item.partition("=")
        if key == "t":
            timestamp = value
        elif key == "v1":
            signatures.append(value)
    try:
        timestamp_value = int(timestamp) if timestamp else 0
    except ValueError:
        timestamp_value = 0
    signed = f"{timestamp}.".encode() + raw if timestamp else b""
    expected = hmac.new(settings.stripe_webhook_secret.encode(), signed, hashlib.sha256).hexdigest()
    if not timestamp or abs(datetime.now(timezone.utc).timestamp() - timestamp_value) > 300 or not settings.stripe_webhook_secret or not any(
            hmac.compare_digest(expected, signature) for signature in signatures):
        raise HTTPException(400, "invalid Stripe webhook signature")
    event = json.loads(raw)
    session = (event.get("data") or {}).get("object") or {}
    if event.get("type") == "checkout.session.completed" and session.get("payment_status") == "paid":
        await complete_reference(db, str(session.get("client_reference_id", "")), "stripe",
                                 session.get("amount_total"), session.get("currency"))
    return {"received": True}
