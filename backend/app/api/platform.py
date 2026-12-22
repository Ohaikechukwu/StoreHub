import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.authorization import create_default_roles
from app.core.licensing import get_licensed_modules, membership_modules, normalize_licensed_modules
from app.core.security import CurrentActor, current_actor, hash_password, require_platform_super_admin
from app.db.session import get_db
from app.models.audit import AuditEvent
from app.services.audit_presentation import describe_audit_events
from app.models.edge import StoreNode
from app.services.store_node_readiness import offline_node_readiness
from app.models.licensing import AdminSystemLicense, LicensePayment, LicensePlan, TenantModuleLicense
from app.models.organization import Branch, Tenant, TenantSettings
from app.models.inventory import ProductBatch, StockBalance
from app.models.catalog import Product
from app.models.sales import CashPoint
from app.models.user import TenantMembership, User
from app.schemas.platform import (
    AdminSystemLicenseUpdate,
    LicensePlanCreate,
    LicensePlanUpdate,
    PlatformMemberModuleUpdate,
    PlatformStockZeroRequest,
    PlatformTenantCreate,
    PlatformTenantLicenseUpdate,
    PlatformTenantOperatingModeUpdate,
    PlatformTenantStatusUpdate,
    PlatformTenantSubscriptionUpdate,
)
from app.services.audit import audit
from app.services.inventory import reset_stock_to_zero

router = APIRouter(prefix="/platform", tags=["platform administration"])


async def require_platform_portal_support(
    actor: CurrentActor = Depends(current_actor),
) -> CurrentActor:
    """Allow platform support staff to recover a tenant's opaque portal ID.

    This deliberately grants no tenant-management capability to a
    ``platform_admin``; global super administrators retain that authority.
    """
    if not actor.is_platform_administrator:
        raise HTTPException(404, "not found")
    return actor


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") or "tenant"


def plan_response(plan: LicensePlan) -> dict:
    return {"id": str(plan.id), "name": plan.name, "description": plan.description,
            "company_limit": plan.company_limit, "cash_point_limit": plan.cash_point_limit,
            "modules": plan.modules or [],
            "amount": plan.amount, "currency": plan.currency,
            "branding_available": plan.branding_available,
            "branding_addon_amount": plan.branding_addon_amount, "active": plan.active,
            "sort_order": plan.sort_order}


def license_payment_response(payment: LicensePayment, tenant: Tenant | None, user: User | None) -> dict:
    """Platform-safe payment ledger row; provider or card data is never exposed."""
    payload = payment.payload or {}
    transaction = payload.get("provider_transaction") if isinstance(payload, dict) else None
    return {
        "id": str(payment.id),
        "reference": payment.reference,
        "provider": payment.provider,
        "status": payment.status,
        "license_kind": payment.license_kind,
        "amount": payment.amount,
        "currency": payment.currency,
        "plan_name": payload.get("plan_name") if isinstance(payload, dict) else None,
        "branding_enabled": bool(payload.get("branding_enabled", False)) if isinstance(payload, dict) else False,
        "tenant_id": str(tenant.id) if tenant else None,
        "tenant_public_id": str(tenant.public_id) if tenant else None,
        "tenant_name": tenant.name if tenant else None,
        "tenant_slug": tenant.slug if tenant else None,
        "payer_name": user.full_name if user else None,
        "payer_email": user.email if user else None,
        "provider_transaction_id": transaction.get("id") if isinstance(transaction, dict) else None,
        "provider_paid_at": transaction.get("paid_at") if isinstance(transaction, dict) else None,
        "provider_channel": transaction.get("channel") if isinstance(transaction, dict) else None,
        "created_at": payment.created_at.isoformat(),
        "updated_at": payment.updated_at.isoformat(),
    }


def validate_plan(data: LicensePlanCreate) -> list[str]:
    try:
        modules = normalize_licensed_modules(data.modules)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if data.company_limit == 0 and data.cash_point_limit <= 1 and not modules:
        raise HTTPException(422, "a pricing plan must include company capacity, modules, or both")
    if data.branding_available and data.branding_addon_amount <= 0:
        raise HTTPException(422, "set a positive annual branding add-on amount")
    return modules


async def sync_plan_module_entitlements(db: AsyncSession, tenant: Tenant, modules: list[str],
                                        expires_at: datetime) -> None:
    """Keep a tenant assigned to a plan aligned with that plan's modules."""
    existing = {item.module: item for item in (await db.scalars(select(TenantModuleLicense).where(
        TenantModuleLicense.tenant_id == tenant.id))).all()}
    for module in modules:
        if module in existing:
            existing[module].active, existing[module].expires_at = True, expires_at
        else:
            db.add(TenantModuleLicense(tenant_id=tenant.id, module=module, expires_at=expires_at))
    for module, record in existing.items():
        if module not in modules:
            record.active = False
    tenant.licensed_modules = modules


async def apply_subscription_plan(db: AsyncSession, tenant: Tenant, plan: LicensePlan,
                                  branding_enabled: bool = False) -> datetime:
    """Apply one paid/assigned plan as the tenant's authoritative entitlement."""
    configured_points = await db.scalar(select(func.count(CashPoint.id)).where(
        CashPoint.tenant_id == tenant.id, CashPoint.active.is_(True)))
    if plan.cash_point_limit < int(configured_points or 0):
        raise HTTPException(
            422,
            f"{plan.name} allows {plan.cash_point_limit} POS terminals, but this company already has "
            f"{int(configured_points or 0)} active terminals",
        )
    expiry = datetime.now(timezone.utc) + timedelta(days=365)
    modules = list(plan.modules or [])
    await sync_plan_module_entitlements(db, tenant, modules, expiry)
    tenant.license_plan_id = plan.id
    tenant.license_plan_expires_at = expiry
    tenant.cash_point_limit = plan.cash_point_limit
    if branding_enabled and not plan.branding_available:
        raise HTTPException(422, "branding is not available with this pricing plan")
    tenant.branding_licensed = branding_enabled
    tenant.branding_license_expires_at = expiry if branding_enabled else None
    return expiry


def tenant_subscription_response(tenant: Tenant, plan: LicensePlan | None) -> dict:
    return {
        "license_plan_id": str(tenant.license_plan_id) if tenant.license_plan_id else None,
        "license_plan_name": plan.name if plan else None,
        "license_plan_expires_at": tenant.license_plan_expires_at.isoformat()
        if tenant.license_plan_expires_at else None,
        "cash_point_limit": tenant.cash_point_limit,
        "branding_licensed": tenant.branding_licensed,
        "branding_license_expires_at": tenant.branding_license_expires_at.isoformat()
        if tenant.branding_license_expires_at else None,
    }


async def tenant_operating_mode_response(db: AsyncSession, tenant: Tenant) -> dict:
    """Describe the tenant's intended deployment and its node readiness.

    A mode selection alone must never claim that a location can work offline.
    The node is ready only once an active local installation has been enrolled.
    """
    nodes = (await db.scalars(select(StoreNode).where(
        StoreNode.tenant_id == tenant.id,
        StoreNode.active.is_(True),
    ))).all()
    count = len(nodes)
    readiness = [offline_node_readiness(node) for node in nodes]
    healthy_nodes = [node for node, evidence in zip(nodes, readiness)
                     if evidence["requirements"]["recent_healthy_heartbeat"]]
    healthy_count = len(healthy_nodes)
    if tenant.operating_mode == "online":
        setup_status = "not_required"
    elif not count:
        setup_status = "setup_required"
    elif not healthy_count:
        setup_status = "awaiting_connection"
    elif any(not evidence["requirements"]["bootstrap_completed"] for evidence in readiness):
        setup_status = "bootstrap_required"
    elif any(not evidence["requirements"]["outbox_reconciled"] for evidence in readiness):
        setup_status = "synchronizing"
    elif any(not evidence["requirements"]["fresh_acknowledged_backup"] for evidence in readiness):
        setup_status = "backup_required"
    elif any(not evidence["requirements"]["backup_restore_verified"] for evidence in readiness):
        setup_status = "restore_verification_required"
    elif any(not evidence["requirements"]["platform_go_live_approved"] for evidence in readiness):
        setup_status = "approval_required"
    else:
        setup_status = "ready"
    return {
        "operating_mode": tenant.operating_mode,
        "active_store_node_count": count,
        "healthy_store_node_count": healthy_count,
        "offline_setup_status": setup_status,
    }


@router.get("/license-plans")
async def list_license_plans(actor: CurrentActor = Depends(require_platform_super_admin),
                             db: AsyncSession = Depends(get_db)):
    plans = (await db.scalars(select(LicensePlan).order_by(
        LicensePlan.sort_order, LicensePlan.amount, LicensePlan.name))).all()
    return [plan_response(plan) for plan in plans]


@router.get("/license-payments")
async def list_license_payments(
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Cross-tenant subscription payment ledger for platform reconciliation."""
    rows = (await db.execute(
        select(LicensePayment, Tenant, User)
        .outerjoin(Tenant, Tenant.id == LicensePayment.tenant_id)
        .join(User, User.id == LicensePayment.user_id)
        .order_by(LicensePayment.created_at.desc())
        .limit(500)
    )).all()
    return [license_payment_response(payment, tenant, user) for payment, tenant, user in rows]


@router.post("/license-plans")
async def create_license_plan(data: LicensePlanCreate,
                              actor: CurrentActor = Depends(require_platform_super_admin),
                              db: AsyncSession = Depends(get_db)):
    modules = validate_plan(data)
    if await db.scalar(select(LicensePlan).where(LicensePlan.name == data.name.strip())):
        raise HTTPException(409, "a pricing plan with this name already exists")
    plan = LicensePlan(name=data.name.strip(), description=data.description.strip(),
                       company_limit=data.company_limit, cash_point_limit=data.cash_point_limit,
                       modules=modules, amount=data.amount,
                       currency=data.currency.upper(), branding_available=data.branding_available,
                       branding_addon_amount=data.branding_addon_amount,
                       active=data.active, sort_order=data.sort_order)
    db.add(plan)
    await db.flush()
    await audit(db, actor.tenant_id, "platform.license_plan_created", "license_plan", str(plan.id),
                plan_response(plan), str(actor.user_id))
    await db.commit()
    return plan_response(plan)


@router.put("/license-plans/{plan_id}")
async def update_license_plan(plan_id: uuid.UUID, data: LicensePlanUpdate,
                              actor: CurrentActor = Depends(require_platform_super_admin),
                              db: AsyncSession = Depends(get_db)):
    plan = await db.get(LicensePlan, plan_id)
    if not plan:
        raise HTTPException(404, "pricing plan not found")
    modules = validate_plan(data)
    duplicate = await db.scalar(select(LicensePlan).where(
        LicensePlan.name == data.name.strip(), LicensePlan.id != plan.id))
    if duplicate:
        raise HTTPException(409, "a pricing plan with this name already exists")
    assigned_tenants = (await db.scalars(select(Tenant).where(
        Tenant.license_plan_id == plan.id))).all()
    for tenant in assigned_tenants:
        configured_points = await db.scalar(select(func.count(CashPoint.id)).where(
            CashPoint.tenant_id == tenant.id, CashPoint.active.is_(True)))
        if data.cash_point_limit < int(configured_points or 0):
            raise HTTPException(
                422,
                f"cannot reduce this plan to {data.cash_point_limit} POS terminals: "
                f"{tenant.name} has {int(configured_points or 0)} active terminals",
            )
    before = plan_response(plan)
    plan.name, plan.description, plan.company_limit, plan.cash_point_limit, plan.modules = (
        data.name.strip(), data.description.strip(), data.company_limit, data.cash_point_limit, modules)
    plan.amount, plan.currency, plan.branding_available, plan.branding_addon_amount, plan.active, plan.sort_order = (
        data.amount, data.currency.upper(), data.branding_available, data.branding_addon_amount,
        data.active, data.sort_order)
    # Existing subscribers remain tied to this plan, so its POS capacity stays
    # authoritative after an edit as well as after assignment or payment.
    for tenant in assigned_tenants:
        tenant.cash_point_limit = data.cash_point_limit
        await sync_plan_module_entitlements(
            db,
            tenant,
            modules,
            tenant.license_plan_expires_at or datetime.now(timezone.utc),
        )
    await audit(db, actor.tenant_id, "platform.license_plan_updated", "license_plan", str(plan.id),
                plan_response(plan), str(actor.user_id), before=before)
    await db.commit()
    return plan_response(plan)


@router.get("/tenants")
async def list_tenants(
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    rows = (await db.execute(select(Tenant, TenantSettings).outerjoin(
        TenantSettings, TenantSettings.tenant_id == Tenant.id).order_by(Tenant.name))).all()
    result = []
    for tenant, settings in rows:
        plan = await db.get(LicensePlan, tenant.license_plan_id) if tenant.license_plan_id else None
        owner = await db.scalar(select(User).join(
            TenantMembership, TenantMembership.user_id == User.id).where(
                TenantMembership.tenant_id == tenant.id,
                TenantMembership.role == "owner").order_by(User.created_at))
        result.append({
            "id": str(tenant.id), "public_id": str(tenant.public_id), "name": tenant.name, "slug": tenant.slug,
            "custom_domain": tenant.custom_domain, "currency": tenant.currency,
            "active": tenant.active,
            **tenant_subscription_response(tenant, plan),
            **await tenant_operating_mode_response(db, tenant),
            "licensed_modules": await get_licensed_modules(db, tenant.id),
            "brand_name": settings.brand_name if settings else tenant.name,
            "owner_email": owner.email if owner else None,
        })
    return result


@router.get("/tenant-portals")
async def list_tenant_portals(
    actor: CurrentActor = Depends(require_platform_portal_support),
    db: AsyncSession = Depends(get_db),
):
    """Read-only portal recovery directory for platform support staff."""
    tenants = (await db.scalars(select(Tenant).order_by(Tenant.name))).all()
    return [
        {
            "id": str(tenant.id),
            "public_id": str(tenant.public_id),
            "name": tenant.name,
            "slug": tenant.slug,
            "active": tenant.active,
        }
        for tenant in tenants
    ]


@router.post("/tenants")
async def create_tenant(
    data: PlatformTenantCreate,
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    slug = data.tenant_slug or slugify(data.tenant_name)
    if await db.scalar(select(Tenant).where(Tenant.slug == slug)):
        raise HTTPException(409, "tenant slug is already in use")
    email = str(data.owner_email).lower()
    plan = await db.get(LicensePlan, data.license_plan_id)
    if not plan or not plan.active:
        raise HTTPException(422, "select an active base pricing plan")
    if plan.company_limit < 1:
        raise HTTPException(422, "a tenant must be created with a pricing plan that includes company capacity")
    tenant = Tenant(name=data.tenant_name, slug=slug, currency=data.currency.upper(),
                    licensed_modules=list(plan.modules or []), license_plan_id=plan.id,
                    cash_point_limit=plan.cash_point_limit, operating_mode=data.operating_mode)
    db.add(tenant)
    await db.flush()
    annual_expiry = await apply_subscription_plan(db, tenant, plan, data.branding_enabled)
    user = await db.scalar(select(User).where(User.email == email))
    if not user:
        user = User(email=email, full_name=data.owner_full_name,
                    password_hash=hash_password(data.owner_password))
        db.add(user)
        await db.flush()
    owned_count = await db.scalar(select(func.count()).select_from(TenantMembership).where(
        TenantMembership.user_id == user.id, TenantMembership.role == "owner",
        TenantMembership.active.is_(True)))
    if int(owned_count or 0) >= plan.company_limit:
        raise HTTPException(422, "company license limit must cover all companies owned by this administrator")
    license_record = await db.scalar(select(AdminSystemLicense).where(
        AdminSystemLicense.user_id == user.id))
    if license_record:
        license_record.company_limit, license_record.expires_at, license_record.active = (
            plan.company_limit, annual_expiry, True)
    else:
        db.add(AdminSystemLicense(user_id=user.id, company_limit=plan.company_limit,
                                  expires_at=annual_expiry))
    roles = await create_default_roles(db, tenant.id)
    membership = TenantMembership(tenant_id=tenant.id, user_id=user.id,
                                  role="owner", role_id=roles["owner"].id,
                                  branch_ids=[])
    db.add(membership)
    db.add(TenantSettings(tenant_id=tenant.id, brand_name=tenant.name,
                          enabled_modules=["store", "inventory", "stock", "accounting"]))
    await audit(db, actor.tenant_id, "platform.tenant_created", "tenant", str(tenant.id), {
        "tenant_name": tenant.name, "tenant_slug": tenant.slug,
        "owner_email": user.email, "company_limit": plan.company_limit,
        "license_plan_id": str(plan.id), "license_plan_name": plan.name,
        "cash_point_limit": plan.cash_point_limit, "licensed_modules": tenant.licensed_modules,
        "branding_licensed": tenant.branding_licensed,
        "operating_mode": tenant.operating_mode,
    }, str(actor.user_id))
    await db.commit()
    return {"id": str(tenant.id), "name": tenant.name, "slug": tenant.slug,
            "owner_email": user.email, "active": tenant.active,
            **tenant_subscription_response(tenant, plan),
            **await tenant_operating_mode_response(db, tenant),
            "licensed_modules": tenant.licensed_modules}


@router.patch("/tenants/{tenant_id}/status")
async def update_tenant_status(
    tenant_id: uuid.UUID,
    data: PlatformTenantStatusUpdate,
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    tenant.active = data.active
    await audit(db, actor.tenant_id, "platform.tenant_status_changed", "tenant",
                str(tenant.id), {"active": data.active}, str(actor.user_id))
    await db.commit()
    return {"id": str(tenant.id), "active": tenant.active}


@router.get("/tenants/{tenant_id}/stock/summary")
async def tenant_stock_summary(
    tenant_id: uuid.UUID,
    branch_id: uuid.UUID | None = None,
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Non-zero stock balances of a tenant, for the platform stock-zero dialog."""
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    filters = [StockBalance.tenant_id == tenant_id, StockBalance.quantity != 0]
    if branch_id:
        filters.append(StockBalance.branch_id == branch_id)
    rows = (await db.execute(
        select(StockBalance, Product, Branch)
        .join(Product, Product.id == StockBalance.product_id)
        .join(Branch, Branch.id == StockBalance.branch_id)
        .where(*filters)
        .order_by(Branch.name, Product.name)
    )).all()
    return {
        # The dialog needs the slug for its typed confirmation even when it is
        # opened from inside a tenant workspace, where only the id is known.
        "tenant": {"id": str(tenant.id), "name": tenant.name, "slug": tenant.slug},
        "items": [
            {
                "product_id": str(balance.product_id),
                "sku": product.sku,
                "name": product.name,
                "branch_id": str(balance.branch_id),
                "branch_name": branch.name,
                "quantity": str(balance.quantity),
            }
            for balance, product, branch in rows
        ],
    }


@router.post("/tenants/{tenant_id}/stock/zero")
async def zero_tenant_stock(
    tenant_id: uuid.UUID,
    data: PlatformStockZeroRequest,
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Zero a tenant's stock (all branches, or scoped) as a platform super admin.

    Every depletion is written as a stock_reset movement through the normal
    ledger path and the audit event snapshots the complete before-state, so
    the action is fully reconstructable afterwards.
    """
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    try:
        result = await reset_stock_to_zero(db, tenant_id, {
            "reason": data.reason,
            "branch_id": data.branch_id,
            "product_ids": data.product_ids,
        }, actor.user_id, str(actor.user_id))
    except ValueError as caught:
        await db.rollback()
        raise HTTPException(400, str(caught)) from caught
    await audit(db, actor.tenant_id, "platform.tenant_stock_zero_requested", "tenant",
                str(tenant.id), {**result, "reason": data.reason,
                                 "branch_id": str(data.branch_id) if data.branch_id else None},
                str(actor.user_id))
    await db.commit()
    return result


@router.patch("/tenants/{tenant_id}/operating-mode")
async def update_tenant_operating_mode(
    tenant_id: uuid.UUID,
    data: PlatformTenantOperatingModeUpdate,
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Set the tenant deployment policy without changing its cloud identity.

    Selecting offline or hybrid deliberately leaves the tenant in
    ``setup_required`` until platform staff enrol a physical store node.
    Existing cloud tenants can therefore be upgraded to hybrid safely.
    """
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    before = tenant.operating_mode
    tenant.operating_mode = data.operating_mode
    response = await tenant_operating_mode_response(db, tenant)
    await audit(db, actor.tenant_id, "platform.tenant_operating_mode_changed", "tenant",
                str(tenant.id), response, str(actor.user_id), before={"operating_mode": before})
    await db.commit()
    return {"id": str(tenant.id), **response}


@router.patch("/tenants/{tenant_id}/license")
async def update_tenant_license(
    tenant_id: uuid.UUID,
    data: PlatformTenantLicenseUpdate,
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    if data.licensed_modules is not None:
        try:
            modules = normalize_licensed_modules(data.licensed_modules)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        expires_at = datetime.now(timezone.utc) + timedelta(days=365)
        existing = {item.module: item for item in (await db.scalars(select(TenantModuleLicense).where(
            TenantModuleLicense.tenant_id == tenant.id))).all()}
        for module in modules:
            if module in existing:
                existing[module].active, existing[module].expires_at = True, expires_at
            else:
                db.add(TenantModuleLicense(tenant_id=tenant.id, module=module, expires_at=expires_at))
        for module, record in existing.items():
            if module not in modules:
                record.active = False
        tenant.licensed_modules = modules
    if data.licensed_modules is None:
        raise HTTPException(422, "POS terminal capacity is determined by the assigned pricing plan")
    await audit(db, actor.tenant_id, "platform.tenant_license_updated", "tenant", str(tenant.id),
                {"licensed_modules": tenant.licensed_modules,
                 "cash_point_limit": tenant.cash_point_limit}, str(actor.user_id))
    await db.commit()
    return {"id": str(tenant.id), "licensed_modules": tenant.licensed_modules,
            "cash_point_limit": tenant.cash_point_limit}


@router.patch("/tenants/{tenant_id}/subscription-plan")
async def assign_tenant_subscription_plan(
    tenant_id: uuid.UUID,
    data: PlatformTenantSubscriptionUpdate,
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    """Platform staff may assign a plan; paid checkout uses the same entitlement model."""
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    plan = await db.get(LicensePlan, data.license_plan_id)
    if not plan or not plan.active:
        raise HTTPException(422, "select an active pricing plan")
    before = tenant_subscription_response(tenant, await db.get(LicensePlan, tenant.license_plan_id)
                                          if tenant.license_plan_id else None)
    expiry = await apply_subscription_plan(db, tenant, plan, data.branding_enabled)
    after = tenant_subscription_response(tenant, plan)
    await audit(db, actor.tenant_id, "platform.tenant_subscription_assigned", "tenant", str(tenant.id),
                {**after, "expires_at": expiry.isoformat()}, str(actor.user_id), before=before)
    await db.commit()
    return {"id": str(tenant.id), **after, "licensed_modules": tenant.licensed_modules}


@router.put("/users/{user_id}/system-license")
async def update_system_license(
    user_id: uuid.UUID,
    data: AdminSystemLicenseUpdate,
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    if not await db.get(User, user_id):
        raise HTTPException(404, "user not found")
    record = await db.scalar(select(AdminSystemLicense).where(AdminSystemLicense.user_id == user_id))
    expires_at = datetime.now(timezone.utc) + timedelta(days=365)
    if record:
        record.company_limit, record.expires_at, record.active = data.company_limit, expires_at, True
    else:
        db.add(AdminSystemLicense(user_id=user_id, company_limit=data.company_limit,
                                  expires_at=expires_at))
    await audit(db, actor.tenant_id, "platform.system_license_updated", "user", str(user_id),
                {"company_limit": data.company_limit, "expires_at": expires_at.isoformat()},
                str(actor.user_id))
    await db.commit()
    return {"user_id": str(user_id), "company_limit": data.company_limit,
            "expires_at": expires_at.isoformat(), "active": True}


@router.get("/tenants/{tenant_id}/members")
async def list_tenant_members(
    tenant_id: uuid.UUID,
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    rows = (await db.execute(select(TenantMembership, User).join(
        User, User.id == TenantMembership.user_id).where(
            TenantMembership.tenant_id == tenant.id).order_by(User.full_name))).all()
    result = []
    tenant_modules = await get_licensed_modules(db, tenant.id)
    for membership, user in rows:
        system_license = await db.scalar(select(AdminSystemLicense).where(
            AdminSystemLicense.user_id == user.id))
        result.append({
            "user_id": str(membership.user_id), "full_name": user.full_name, "email": user.email,
            "role": membership.role, "active": membership.active and user.active,
            "licensed_modules": membership_modules(tenant_modules, membership),
            "system_license": {
                "company_limit": system_license.company_limit,
                "expires_at": system_license.expires_at.isoformat(),
                "active": system_license.active,
            } if system_license else None,
        })
    return result


@router.patch("/tenants/{tenant_id}/members/{user_id}/modules")
async def update_member_modules(
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    data: PlatformMemberModuleUpdate,
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    tenant = await db.get(Tenant, tenant_id)
    if not tenant:
        raise HTTPException(404, "tenant not found")
    try:
        modules = normalize_licensed_modules(data.licensed_modules)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if not set(modules).issubset(set(await get_licensed_modules(db, tenant.id))):
        raise HTTPException(422, "member modules must be included in the tenant license")
    membership = await db.scalar(select(TenantMembership).where(
        TenantMembership.tenant_id == tenant.id, TenantMembership.user_id == user_id))
    if not membership:
        raise HTTPException(404, "tenant member not found")
    attributes = dict(membership.attributes or {})
    attributes["licensed_modules"] = modules
    membership.attributes = attributes
    await audit(db, actor.tenant_id, "platform.member_module_access_updated", "tenant_membership",
                str(membership.id), {"tenant_id": str(tenant.id), "user_id": str(user_id),
                                     "licensed_modules": modules}, str(actor.user_id))
    await db.commit()
    return {"user_id": str(user_id), "licensed_modules": modules}


@router.get("/audit")
async def platform_audit(
    actor: CurrentActor = Depends(require_platform_super_admin),
    db: AsyncSession = Depends(get_db),
):
    events = (await db.scalars(select(AuditEvent).order_by(
        AuditEvent.created_at.desc()).limit(1000))).all()
    descriptions = await describe_audit_events(db, list(events))
    return [{"id": str(item.id), "tenant_id": str(item.tenant_id),
             "action": item.action, "entity_type": item.entity_type,
             "entity_id": item.entity_id, "actor_id": str(item.actor_id)
             if item.actor_id else None, "reason": item.reason,
             **descriptions[item.id]} for item in events]
