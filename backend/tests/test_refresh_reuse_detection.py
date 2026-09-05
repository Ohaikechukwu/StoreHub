"""Replaying a rotated refresh token must kill the whole session family."""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables
from app.api.auth import revoke_session_chain
from app.models.base import Base
from app.models.security import AuthSession, AuthEvent
from app.models.organization import Tenant
from app.models.user import User


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


def make_session_row(user_id, tenant_id, session_id, replaced_by=None,
                     revoked=False, expires_in_days=14):
    now = datetime.now(timezone.utc)
    return AuthSession(
        user_id=user_id, tenant_id=tenant_id, session_id=session_id,
        expires_at=now + timedelta(days=expires_in_days),
        revoked_at=now if revoked else None, replaced_by=replaced_by,
    )


@pytest.mark.asyncio
async def test_replayed_session_revokes_its_descendants():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="T", slug=f"t-{uuid.uuid4().hex[:8]}")
        user = User(email=f"u-{uuid.uuid4().hex[:8]}@example.test", password_hash="x",
                    full_name="U")
        db.add_all([tenant, user])
        await db.flush()

        # Chain: A -> B -> C. A and B are rotated (revoked); C is live.
        chain = [
            make_session_row(user.id, tenant.id, "session-A", replaced_by="session-B", revoked=True),
            make_session_row(user.id, tenant.id, "session-B", replaced_by="session-C", revoked=True),
            make_session_row(user.id, tenant.id, "session-C"),
        ]
        db.add_all(chain)
        await db.flush()

        # An attacker replays A.
        await revoke_session_chain(db, user.id, "session-A")
        await db.commit()

        live = (await db.scalars(select(AuthSession).where(
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
        ).with_only_columns(AuthSession.session_id))).all()
        assert live == [], f"chain should be fully revoked, found: {live}"
    await engine.dispose()


@pytest.mark.asyncio
async def test_chain_revocation_stops_at_unrelated_sessions():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="T2", slug=f"t2-{uuid.uuid4().hex[:8]}")
        user = User(email=f"u2-{uuid.uuid4().hex[:8]}@example.test", password_hash="x",
                    full_name="U2")
        db.add_all([tenant, user])
        await db.flush()
        db.add_all([
            make_session_row(user.id, tenant.id, "root", replaced_by="child", revoked=True),
            make_session_row(user.id, tenant.id, "child"),
            # A separate login session that must survive.
            make_session_row(user.id, tenant.id, "other-device"),
        ])
        await db.flush()
        await revoke_session_chain(db, user.id, "root")
        await db.commit()
        live = sorted((await db.scalars(select(AuthSession.session_id).where(
            AuthSession.user_id == user.id,
            AuthSession.revoked_at.is_(None),
        ))).all())
        assert live == ["other-device"]
    await engine.dispose()
