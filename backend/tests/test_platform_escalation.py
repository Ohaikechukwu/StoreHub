"""Regression tests for the platform privilege escalation (audit finding #01).

The pre-fix chain: a tenant owner created a *tenant-local* role named
``platform_super_admin`` (no permission grants needed), assigned it to
themselves via membership update, and passed the name-based platform guard on
every platform route. These tests assert the identity-based boundary holds.
"""
import uuid
from datetime import timedelta

import pytest
from fastapi import HTTPException
from fastapi import Request
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables for the test schema
from app.core.authorization import create_default_roles, seed_global_roles
from app.core.platform_roles import trusted_platform_role
from app.core.security import current_actor, hash_password, issue_token, require_platform_super_admin
from app.models.base import Base
from app.models.organization import Tenant
from app.models.rbac import Role
from app.models.user import TenantMembership, User
from app.schemas.user import MembershipUpdate
from app.services.rbac import create_role


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def seed_owner_with_tenant(db):
    await seed_global_roles(db)
    tenant = Tenant(name="Acme Retail", slug=f"acme-{uuid.uuid4().hex[:8]}")
    db.add(tenant)
    await db.flush()
    await create_default_roles(db, tenant.id)
    owner = User(email=f"owner-{uuid.uuid4().hex[:8]}@example.test", full_name="Tenant Owner",
                 password_hash=hash_password("Correct!Horse1"))
    db.add(owner)
    await db.flush()
    membership = TenantMembership(tenant_id=tenant.id, user_id=owner.id, role="owner",
                                  branch_ids=[])
    db.add(membership)
    await db.commit()
    return tenant, owner, membership


@pytest.mark.asyncio
async def test_owner_cannot_create_tenant_local_platform_named_role():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, owner, membership = await seed_owner_with_tenant(db)
        with pytest.raises(ValueError, match="reserved"):
            await create_role(db, tenant.id, {
                "name": "platform_super_admin", "is_global": False,
                "permission_codes": [],
            })
        await db.rollback()


@pytest.mark.asyncio
async def test_owner_cannot_assign_platform_named_role_even_if_present():
    """A legacy/injected local role with the platform name must be unusable."""
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, owner, membership = await seed_owner_with_tenant(db)
        # Simulate a role row that predates the name reservation.
        fake = Role(tenant_id=tenant.id, name="platform_super_admin",
                    description="look-alike", is_system=False, is_global=False)
        db.add(fake)
        await db.flush()

        from app.api.auth import update_membership
        with pytest.raises(HTTPException) as excinfo:
            await update_membership(
                owner.id,
                MembershipUpdate(role="platform_super_admin"),
                actor=type("A", (), {"user_id": owner.id, "tenant_id": tenant.id, "role": "owner",
                                     "branch_ids": set(), "attributes": {},
                                     "membership_attributes": {},
                                     "is_platform_super_admin": False})(),
                db=db,
            )
        assert excinfo.value.status_code == 403


@pytest.mark.asyncio
async def test_owner_cannot_store_arbitrary_platform_role_string():
    """No Role row matching the name: the raw string must not be stored."""
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, owner, membership = await seed_owner_with_tenant(db)

        from app.api.auth import update_membership
        target = User(email=f"staff-{uuid.uuid4().hex[:8]}@example.test",
                      full_name="Staff", password_hash=hash_password("Correct!Horse1"))
        db.add(target)
        await db.flush()
        db.add(TenantMembership(tenant_id=tenant.id, user_id=target.id, role="staff",
                                branch_ids=[]))
        await db.flush()

        with pytest.raises(HTTPException) as excinfo:
            await update_membership(
                target.id,
                MembershipUpdate(role="platform_super_admin"),
                actor=type("A", (), {"user_id": owner.id, "tenant_id": tenant.id, "role": "owner",
                                     "branch_ids": set(), "attributes": {},
                                     "membership_attributes": {},
                                     "is_platform_super_admin": False})(),
                db=db,
            )
        assert excinfo.value.status_code == 403
        stored = await db.scalar(select(TenantMembership.role).where(
            TenantMembership.user_id == target.id, TenantMembership.tenant_id == tenant.id))
        assert stored == "staff"


@pytest.mark.asyncio
async def test_name_only_platform_membership_fails_platform_guard():
    """A membership with the name but no global role_id gets 404, like any outsider."""
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, owner, membership = await seed_owner_with_tenant(db)
        membership.role = "platform_super_admin"
        membership.role_id = None  # name only, no trusted identity
        await db.commit()

        from app.core.security import CurrentActor
        actor = CurrentActor(
            user_id=owner.id, tenant_id=tenant.id, role="platform_super_admin",
            branch_ids=set(), attributes={}, membership_attributes={},
            is_platform_super_admin=False,
        )
        with pytest.raises(HTTPException) as excinfo:
            await require_platform_super_admin(actor=actor)
        assert excinfo.value.status_code == 404


@pytest.mark.asyncio
async def test_missing_membership_is_rejected_without_a_server_error():
    """A revoked or removed membership must fail closed before role resolution."""
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="Acme Retail", slug=f"acme-{uuid.uuid4().hex[:8]}")
        user = User(email=f"unlinked-{uuid.uuid4().hex[:8]}@example.test", full_name="Unlinked",
                    password_hash=hash_password("Correct!Horse1"))
        db.add_all([tenant, user])
        await db.commit()
        token = issue_token(user.id, tenant.id, "staff", [], "access", timedelta(minutes=5))
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

        with pytest.raises(HTTPException) as excinfo:
            await current_actor(request=request, credentials=credentials, db=db)
        assert excinfo.value.status_code == 401


@pytest.mark.asyncio
async def test_non_system_global_platform_duplicate_is_not_trusted():
    """A global look-alike created before the fix is never a platform identity."""
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, owner, membership = await seed_owner_with_tenant(db)
        fake = Role(tenant_id=None, name="platform_super_admin", description="legacy rogue",
                    is_system=False, is_global=True)
        db.add(fake)
        await db.flush()
        membership.role = fake.name
        membership.role_id = fake.id

        assert await trusted_platform_role(db, membership) is None

        from app.core.security import CurrentActor, actor_is_platform_super_admin
        actor = CurrentActor(
            user_id=owner.id, tenant_id=tenant.id, role=fake.name,
            branch_ids=set(), attributes={}, membership_attributes={},
            is_platform_super_admin=await actor_is_platform_super_admin(db, membership),
        )
        with pytest.raises(HTTPException) as excinfo:
            await require_platform_super_admin(actor=actor)
        assert excinfo.value.status_code == 404


@pytest.mark.asyncio
async def test_true_super_admin_can_assign_seeded_platform_support_role():
    """The reservation does not lock out legitimate support-role assignment."""
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, owner, _membership = await seed_owner_with_tenant(db)
        support_role = await db.scalar(select(Role).where(
            Role.tenant_id.is_(None), Role.name == "platform_support",
            Role.is_global.is_(True), Role.is_system.is_(True)))
        assert support_role is not None
        target = User(email=f"support-{uuid.uuid4().hex[:8]}@example.test", full_name="Support",
                      password_hash=hash_password("Correct!Horse1"))
        db.add(target)
        await db.flush()
        target_membership = TenantMembership(
            tenant_id=tenant.id, user_id=target.id, role="staff", branch_ids=[])
        db.add(target_membership)
        await db.flush()

        from app.api.auth import update_membership
        from app.core.security import CurrentActor
        actor = CurrentActor(
            user_id=owner.id, tenant_id=tenant.id, role="owner", branch_ids=set(),
            attributes={}, membership_attributes={}, platform_role="platform_super_admin",
            is_platform_super_admin=True, is_platform_administrator=True,
        )
        await update_membership(
            target.id,
            MembershipUpdate(role="platform_support", role_id=str(support_role.id)),
            actor=actor,
            db=db,
        )
        assert target_membership.role_id == support_role.id


@pytest.mark.asyncio
async def test_true_global_role_membership_passes_platform_guard():
    engine, sessions = await make_session()
    async with sessions() as db:
        await seed_global_roles(db)
        global_role = await db.scalar(select(Role).where(
            Role.tenant_id.is_(None), Role.name == "platform_super_admin",
            Role.is_global.is_(True), Role.is_system.is_(True)))
        assert global_role
        platform_tenant = Tenant(name="Platform", slug="platform")
        db.add(platform_tenant)
        await db.flush()
        admin = User(email=f"root-{uuid.uuid4().hex[:8]}@example.test", full_name="Root",
                     password_hash=hash_password("Correct!Horse1"))
        db.add(admin)
        await db.flush()
        membership = TenantMembership(tenant_id=platform_tenant.id, user_id=admin.id,
                                      role="platform_super_admin", role_id=global_role.id,
                                      branch_ids=[])
        db.add(membership)
        await db.commit()

        from app.core.security import CurrentActor, actor_is_platform_super_admin
        actor = CurrentActor(
            user_id=admin.id, tenant_id=platform_tenant.id, role="platform_super_admin",
            branch_ids=set(), attributes={}, membership_attributes={},
            is_platform_super_admin=await actor_is_platform_super_admin(db, membership),
        )
        assert actor.is_platform_super_admin is True
        result = await require_platform_super_admin(actor=actor)
        assert result is actor
