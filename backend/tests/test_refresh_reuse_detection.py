"""Replaying a rotated refresh token must kill the whole session family."""
import uuid
import hashlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - registers all tables
from app.api.auth import refresh, revoke_session_chain
from app.models.base import Base
from app.models.security import AuthSession, AuthEvent
from app.models.organization import Tenant
from app.models.user import TenantMembership, User
from app.services.auth import issue_authenticated_session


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


@pytest.mark.asyncio
async def test_refresh_cookie_is_opaque_hashed_and_replay_revokes_the_rotated_session():
    engine, sessions = await make_session()
    async with sessions() as db:
        tenant = Tenant(name="Opaque", slug=f"opaque-{uuid.uuid4().hex[:8]}")
        user = User(email=f"opaque-{uuid.uuid4().hex[:8]}@example.test", password_hash="x", full_name="U")
        db.add_all([tenant, user])
        await db.flush()
        membership = TenantMembership(tenant_id=tenant.id, user_id=user.id, role="owner", branch_ids=[])
        db.add(membership)
        await db.flush()

        tokens = await issue_authenticated_session(db, membership, user.id)
        raw_refresh = tokens["refresh_token"]
        assert raw_refresh.count(".") != 2  # not a signed JWT or readable claim container
        original = await db.scalar(select(AuthSession).where(
            AuthSession.refresh_token_hash == hashlib.sha256(raw_refresh.encode()).hexdigest(),
        ))
        assert original is not None
        assert original.refresh_token_hash != raw_refresh

        request = SimpleNamespace(cookies={"superstore_refresh": raw_refresh}, client=None)
        rotated = await refresh(request, Response(), db=db)
        assert rotated["access_token"]
        successor = await db.scalar(select(AuthSession).where(
            AuthSession.session_id == original.replaced_by,
        ))
        assert original.revoked_at is not None
        assert successor is not None and successor.revoked_at is None

        with pytest.raises(HTTPException) as replay:
            await refresh(request, Response(), db=db)
        assert replay.value.status_code == 401
        assert successor.revoked_at is not None
    await engine.dispose()
