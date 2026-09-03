import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables for the test schema
from app.api.employees import add_employee, edit_employee, staff_directory, update_employee_access
from app.core.authorization import create_default_roles
from app.core.security import CurrentActor
from app.models.base import Base
from app.models.organization import Branch, Tenant
from app.models.sales import CashPoint, CashSession
from app.models.security import AuthSession
from app.models.user import TenantMembership, User
from app.schemas.employee import EmployeeAccessUpdate, EmployeeCreate, EmployeeUpdate


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_staff_profile_can_receive_login_and_cannot_be_suspended_with_open_till():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="Staff Test", slug=f"staff-{uuid.uuid4().hex[:8]}")
        manager = User(
            email=f"admin-{uuid.uuid4().hex[:8]}@example.test",
            full_name="Admin User",
            password_hash="test",
        )
        db.add_all([tenant, manager])
        await db.flush()
        roles = await create_default_roles(db, tenant.id)
        db.add(
            TenantMembership(
                tenant_id=tenant.id,
                user_id=manager.id,
                role="admin",
                role_id=roles["admin"].id,
                branch_ids=[],
            )
        )
        branch = Branch(tenant_id=tenant.id, name="Main", code="MAIN")
        db.add(branch)
        await db.commit()
        actor = CurrentActor(manager.id, tenant.id, "admin", set(), {}, {})

        created = await add_employee(
            EmployeeCreate(
                name="Cashier One",
            email=f"cashier-{uuid.uuid4().hex[:8]}@example.com",
                branch_id=branch.id,
                job_title="Sales cashier",
                department="Front office",
                create_login=True,
                temporary_password="Temporary!123",
                access_role="cashier",
                branch_ids=[str(branch.id)],
            ),
            actor,
            db,
        )
        assert created["employee_number"].startswith("EMP-")
        assert created["user_id"]

        directory = await staff_directory(actor, db)
        staff = next(item for item in directory if item["id"] == created["id"])
        assert staff["access"]["has_login"] is True
        assert staff["access"]["password_must_change"] is True
        assert staff["access"]["role"] == "cashier"
        assert staff["branch_name"] == "Main"

        # Primary branch is a UUID in the server-side payload; saving it must
        # remain serializable in the immutable audit record.
        saved_profile = await edit_employee(
            uuid.UUID(created["id"]),
            EmployeeUpdate(branch_id=branch.id, department="Retail operations"),
            actor,
            db,
        )
        assert saved_profile["department"] == "Retail operations"

        staff_user_id = uuid.UUID(created["user_id"])
        point = CashPoint(tenant_id=tenant.id, branch_id=branch.id, number=1)
        db.add(point)
        await db.flush()
        session = CashSession(
            tenant_id=tenant.id,
            branch_id=branch.id,
            cash_point_id=point.id,
            operator_id=staff_user_id,
            session_number=f"CS-{uuid.uuid4().hex[:12]}",
        )
        auth_session = AuthSession(
            tenant_id=tenant.id,
            user_id=staff_user_id,
            session_id=f"AUTH-{uuid.uuid4().hex[:16]}",
            expires_at=datetime.now(timezone.utc) + timedelta(days=1),
        )
        db.add_all([session, auth_session])
        await db.commit()

        with pytest.raises(HTTPException, match="close cash session"):
            await edit_employee(
                uuid.UUID(created["id"]), EmployeeUpdate(employment_status="suspended"), actor, db
            )

        session.status = "closed"
        await db.commit()
        suspended = await edit_employee(
            uuid.UUID(created["id"]), EmployeeUpdate(employment_status="suspended"), actor, db
        )
        assert suspended["employment_status"] == "suspended"
        assert suspended["active"] is False
        assert auth_session.revoked_at is not None

        restored = await update_employee_access(
            uuid.UUID(created["id"]), EmployeeAccessUpdate(access_enabled=True), actor, db
        )
        assert restored["access_enabled"] is True
        assert restored["role"] == "cashier"
    await engine.dispose()
