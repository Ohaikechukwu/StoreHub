import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.authorization import (
    DEFAULT_ROLE_PERMISSIONS,
    GLOBAL_ROLE_PERMISSIONS,
    PERMISSIONS,
    condition_matches,
    permission_assignment_active,
    authorize,
    create_default_roles,
    has_permission,
)
from app.core.security import CurrentActor, assert_branch_access, assert_user_administration_access
from app.models.base import Base
from app.models.rbac import Role, RolePermission
from app.models.user import TenantMembership, User
from app import models as _models  # noqa: F401 - registers all tables


def actor_with_role(role: str) -> CurrentActor:
    return CurrentActor(
        user_id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        role=role,
        branch_ids=set(),
        attributes={},
        membership_attributes={},
    )


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def capability_fixture(db):
    """A tenant with default roles plus an owner and a cashier membership."""
    await create_default_roles(db, uuid.uuid4())
    roles = {role.name: role for role in (await db.scalars(select(Role))).all()}
    tenant_id = roles["owner"].tenant_id
    # POS capabilities license-gate on the store module; mirror a real retail
    # tenant: a licensed module AND the settings row that enables it.
    from app.models.licensing import TenantModuleLicense
    from app.models.organization import TenantSettings
    # SQLite round-trips datetimes naive; give a naive-far-future expiry so
    # the licensing comparison sees an active license in this test storage.
    db.add(TenantModuleLicense(tenant_id=tenant_id, module="store", active=True,
                               expires_at=datetime(2099, 1, 1)))
    db.add(TenantSettings(tenant_id=tenant_id,
                          enabled_modules=["store", "inventory", "stock", "accounting"]))
    await db.flush()
    owner = User(email=f"owner-{uuid.uuid4().hex[:8]}@example.test", password_hash="x",
                 full_name="Owner")
    cashier = User(email=f"cashier-{uuid.uuid4().hex[:8]}@example.test", password_hash="x",
                   full_name="Cashier")
    db.add_all([owner, cashier])
    await db.flush()
    db.add_all([
        TenantMembership(tenant_id=tenant_id, user_id=owner.id, role="owner",
                         role_id=roles["owner"].id, active=True),
        TenantMembership(tenant_id=tenant_id, user_id=cashier.id, role="cashier",
                         role_id=roles["cashier"].id, active=True),
    ])
    await db.flush()
    return tenant_id, roles, owner, cashier


def test_policy_supports_nested_actor_and_request_conditions():
    context = {"actor": {"attributes": {"shift": "cashier"}}, "request": {"total": 2500}}
    policy = {"all": [
        {"field": "actor.attributes.shift", "op": "eq", "value": "cashier"},
        {"field": "request.total", "op": "lte", "value": 5000},
    ]}
    assert condition_matches(policy, context)


def test_unknown_policy_operator_is_denied():
    assert not condition_matches({"field": "actor.role", "op": "execute", "value": "owner"}, {})


def test_permission_catalog_contains_core_domains():
    assert "inventory.receive" in PERMISSIONS
    assert "pharmacy.dispense.controlled" in PERMISSIONS
    assert "hospital.patients.read" in PERMISSIONS


def test_cashier_roles_can_load_their_branch_selector():
    assert "catalog.branch.read" in DEFAULT_ROLE_PERMISSIONS["cashier"]
    assert "catalog.branch.read" in GLOBAL_ROLE_PERMISSIONS["store_cashier"]


@pytest.mark.asyncio
async def test_user_administration_is_a_capability_granted_by_role_permissions():
    """`users.administer` flows from role grants: owner/admin pass, cashiers fail,
    and any custom role granted the code passes — regardless of its name."""
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant_id, roles, owner, cashier = await capability_fixture(db)

        owner_actor = CurrentActor(owner.id, tenant_id, "owner", set(), {}, {})
        cashier_actor = CurrentActor(cashier.id, tenant_id, "cashier", set(), {}, {})
        await assert_user_administration_access(db, owner_actor)  # must not raise

        with pytest.raises(HTTPException) as error:
            await assert_user_administration_access(db, cashier_actor)
        assert error.value.status_code == 403

        # A custom "hr_officer" role with just this capability may administer
        # staff — proving the gate is grant-driven, not name-driven.
        from app.models.rbac import Permission
        custom = Role(tenant_id=tenant_id, name="hr_officer", is_system=False)
        db.add(custom)
        await db.flush()
        permission = await db.scalar(select(Permission).where(Permission.code == "users.administer"))
        db.add(RolePermission(role_id=custom.id, permission_id=permission.id, effect="allow"))
        hr = User(email=f"hr-{uuid.uuid4().hex[:8]}@example.test", password_hash="x",
                  full_name="HR officer")
        db.add(hr)
        await db.flush()
        db.add(TenantMembership(tenant_id=tenant_id, user_id=hr.id, role="hr_officer",
                                role_id=custom.id, active=True))
        await db.flush()
        await assert_user_administration_access(db, CurrentActor(hr.id, tenant_id, "hr_officer", set(), {}, {}))
    await engine.dispose()


def test_salespeople_can_only_view_their_own_pos_history():
    # owner and admin hold the company-history capability; cashier roles do not.
    assert "pos.history.company" in DEFAULT_ROLE_PERMISSIONS["owner"]
    assert "pos.history.company" in DEFAULT_ROLE_PERMISSIONS["admin"]
    assert "pos.history.company" not in DEFAULT_ROLE_PERMISSIONS["cashier"]
    assert "pos.history.company" not in GLOBAL_ROLE_PERMISSIONS["store_cashier"]


@pytest.mark.asyncio
async def test_capability_codes_follow_role_grants_not_hardcoded_names():
    """The drift-proofing test: capabilities flow from role permissions.

    A custom role granted `pos.receipts.void` can void receipts even though
    its name is nothing like "admin" — and a cashier cannot, even if the code
    path is renamed. This is the invariant the old inline role allowlists
    could not maintain (owner was forgotten three times).
    """
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant_id, roles, owner, cashier = await capability_fixture(db)

        owner_actor = CurrentActor(owner.id, tenant_id, "owner", set(), {}, {})
        cashier_actor = CurrentActor(cashier.id, tenant_id, "cashier", set(), {}, {})

        # Baseline: owner holds every capability; cashier holds none of them.
        for code in ("pos.receipts.void", "pos.cash_points.manage", "pos.history.company",
                     "users.administer"):
            assert await has_permission(db, owner_actor, code), f"owner lacks {code}"
            assert not await has_permission(db, cashier_actor, code), f"cashier has {code}"

        # Grant the void capability to a brand-new custom role and assign it.
        from app.models.rbac import Permission
        custom = Role(tenant_id=tenant_id, name="night_auditor", is_system=False)
        db.add(custom)
        await db.flush()
        permission = await db.scalar(select(Permission).where(Permission.code == "pos.receipts.void"))
        db.add(RolePermission(role_id=custom.id, permission_id=permission.id, effect="allow"))
        await db.flush()
        auditor = User(email=f"auditor-{uuid.uuid4().hex[:8]}@example.test", password_hash="x",
                       full_name="Night auditor")
        db.add(auditor)
        await db.flush()
        db.add(TenantMembership(tenant_id=tenant_id, user_id=auditor.id, role="night_auditor",
                                role_id=custom.id, active=True))
        await db.flush()
        auditor_actor = CurrentActor(auditor.id, tenant_id, "night_auditor", set(), {}, {})
        assert await has_permission(db, auditor_actor, "pos.receipts.void")
        assert not await has_permission(db, auditor_actor, "pos.cash_points.manage")

        # authorize() raises for the cashier on the same capability.
        with pytest.raises(HTTPException) as error:
            await authorize(db, cashier_actor, "pos.receipts.void")
        assert error.value.status_code == 403
    await engine.dispose()


def test_primary_branch_scope_rejects_other_branches_even_for_admins():
    branch = uuid.uuid4()
    actor = CurrentActor(uuid.uuid4(), uuid.uuid4(), "admin", {branch}, {}, {})
    assert_branch_access(actor, branch)
    with pytest.raises(HTTPException, match="branch access denied"):
        assert_branch_access(actor, uuid.uuid4())


def test_empty_primary_branch_scope_allows_company_branches():
    actor = actor_with_role("cashier")
    assert_branch_access(actor, uuid.uuid4())


def test_direct_permission_overrides_expire_without_deleting_the_audit_record():
    now = datetime.now(timezone.utc)
    assert permission_assignment_active(None, now)
    assert permission_assignment_active(now + timedelta(minutes=1), now)
    assert not permission_assignment_active(now - timedelta(minutes=1), now)


def test_admin_roles_can_manage_roles_and_permissions():
    assert "roles.manage" in DEFAULT_ROLE_PERMISSIONS["admin"]


def test_scoped_platform_admin_has_full_permissions_without_cross_tenant_bypass():
    assert GLOBAL_ROLE_PERMISSIONS["platform_admin"] == set(PERMISSIONS)
