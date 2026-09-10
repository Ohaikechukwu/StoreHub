"""The Platform tenant is the credential boundary for the control plane."""
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables for the test schema
from app.core.authorization import seed_global_roles
from app.core.security import hash_password
from app.models.base import Base
from app.models.organization import Tenant
from app.models.rbac import Role
from app.models.security import AuthEvent
from app.models.user import TenantMembership, User
from app.services.auth import authenticate_user, issue_authenticated_session


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


async def seed_platform_tenant(db, *users_with_roles):
    tenant = Tenant(name="Platform", slug="platform")
    db.add(tenant)
    await db.flush()
    memberships = []
    for email, name, password, role in users_with_roles:
        user = User(email=email, full_name=name, password_hash=hash_password(password))
        db.add(user)
        await db.flush()
        # Bind the seeded global Role row when the name matches one: platform
        # privilege is identity-based, and a membership carrying only the
        # name string is exactly what the escalation fix now rejects.
        global_role = await db.scalar(select(Role).where(
            Role.tenant_id.is_(None), Role.name == role, Role.is_global.is_(True)))
        membership = TenantMembership(tenant_id=tenant.id, user_id=user.id, role=role,
                                      role_id=global_role.id if global_role else None,
                                      branch_ids=[])
        db.add(membership)
        memberships.append((user, membership))
    await db.commit()
    return tenant, memberships


@pytest.mark.asyncio
async def test_platform_console_login_denies_ordinary_members_but_allows_the_tenant_owner():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, ((member, membership),) = await seed_platform_tenant(
            db, (f"staff-{uuid.uuid4().hex[:8]}@example.test", "Staff Owner",
                 "Correct!Horse1", "owner"))

        with pytest.raises(HTTPException) as denied:
            await authenticate_user(
                db, tenant.public_id, member.email, "Correct!Horse1", platform_console=True)
        assert denied.value.status_code == 404
        assert denied.value.detail == "not found"

        # Denial is auditable and must not be mistaken for a credential
        # failure that would lock the account.
        member_user = await db.get(User, member.id)
        assert member_user.failed_login_attempts == 0
        event = await db.scalar(select(AuthEvent).where(
            AuthEvent.event_type == "platform_admin_login_denied",
            AuthEvent.user_id == member.id, AuthEvent.success.is_(False)))
        assert event is not None

        # The ordinary membership is left untouched - no elevated row, no
        # session could have been minted from it.
        await db.refresh(membership)
        assert membership.role == "owner"

        user, tenant_membership = await authenticate_user(
            db, tenant.public_id, member.email, "Correct!Horse1")
        assert user.id == member.id
        assert tenant_membership.id == membership.id
    await engine.dispose()


@pytest.mark.asyncio
async def test_platform_tenant_login_still_rejects_unknown_or_unlinked_users_generically():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant, ((member, _),) = await seed_platform_tenant(
            db, (f"staff-{uuid.uuid4().hex[:8]}@example.test", "Staff Owner",
                 "Correct!Horse1", "owner"))
        outsider = User(email=f"outsider-{uuid.uuid4().hex[:8]}@example.test",
                        full_name="Outsider", password_hash=hash_password("Other!Pass9"))
        db.add(outsider)
        await db.commit()

        # A valid user without a platform membership gets the same generic
        # response as a bad password - the boundary is never disclosed.
        with pytest.raises(HTTPException) as denied:
            await authenticate_user(db, tenant.public_id, outsider.email, "Other!Pass9")
        assert denied.value.status_code == 401
        assert denied.value.detail == "invalid credentials"

        with pytest.raises(HTTPException) as unknown:
            await authenticate_user(db, tenant.public_id, "nobody@example.test", "Whatever!1")
        assert unknown.value.status_code == 401
    await engine.dispose()


@pytest.mark.asyncio
async def test_platform_super_admin_can_sign_in_to_the_platform_tenant():
    engine, sessions = await make_session()
    async with sessions() as db:
        await seed_global_roles(db)
        tenant, ((admin, membership),) = await seed_platform_tenant(
            db, (f"root-{uuid.uuid4().hex[:8]}@example.test", "Root Admin",
                 "Correct!Horse1", "platform_super_admin"))
        global_role = await db.scalar(select(Role).where(
            Role.tenant_id.is_(None), Role.name == "platform_super_admin",
            Role.is_global.is_(True), Role.is_system.is_(True)))
        assert global_role is not None
        membership.role_id = global_role.id
        await db.commit()

        user, authenticated_membership = await authenticate_user(
            db, tenant.public_id, admin.email, "Correct!Horse1")
        assert user.id == admin.id
        assert authenticated_membership.role == "platform_super_admin"
        tokens = await issue_authenticated_session(db, authenticated_membership, user.id)
        assert tokens["access_token"] and tokens["refresh_token"]
        await db.commit()

        event = await db.scalar(select(AuthEvent).where(
            AuthEvent.event_type == "platform_admin_login",
            AuthEvent.user_id == admin.id, AuthEvent.success.is_(True)))
        assert event is not None
        assert await db.get(TenantMembership, membership.id) is not None
    await engine.dispose()


@pytest.mark.asyncio
async def test_platform_super_admin_can_materialize_a_session_in_any_company():
    engine, sessions = await make_session()
    async with sessions() as db:
        await seed_global_roles(db)
        tenant, ((admin, membership),) = await seed_platform_tenant(
            db, (f"root-{uuid.uuid4().hex[:8]}@example.test", "Root Admin",
                 "Correct!Horse1", "platform_super_admin"))
        global_role = await db.scalar(select(Role).where(
            Role.tenant_id.is_(None), Role.name == "platform_super_admin",
            Role.is_global.is_(True), Role.is_system.is_(True)))
        assert global_role is not None
        membership.role_id = global_role.id
        company = Tenant(name="Acme Health", slug=f"acme-{uuid.uuid4().hex[:8]}")
        db.add(company)
        await db.commit()

        user, membership = await authenticate_user(
            db, company.public_id, admin.email, "Correct!Horse1")
        assert membership.tenant_id == company.id
        assert membership.role == "platform_super_admin"
        assert (membership.attributes or {}).get("platform_access") is True
        await db.commit()

        event = await db.scalar(select(AuthEvent).where(
            AuthEvent.event_type == "platform_admin_login",
            AuthEvent.user_id == user.id, AuthEvent.success.is_(True)))
        assert event is not None
    await engine.dispose()
