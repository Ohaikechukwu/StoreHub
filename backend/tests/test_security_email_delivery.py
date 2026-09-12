"""Account recovery must enqueue encrypted, deliverable email work."""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import models as _models  # noqa: F401 - register every mapped table
from app.api.auth import request_email_verification, request_password_reset
from app.core.config import settings
from app.models.base import Base
from app.models.security import SecurityEmailDelivery, SecurityToken
from app.models.user import User
from app.schemas.security import PasswordResetRequest
from app.services.tenant_secret_crypto import decrypt_tenant_secret
from app.services.communication_delivery import DeliveryResult
from app.workers import communications


@pytest.fixture(autouse=True)
def recovery_urls(monkeypatch):
    # Tests must not inherit a developer's configured production frontend.
    monkeypatch.setattr(settings, "password_reset_url", "https://accounts.example.test/reset-password")
    monkeypatch.setattr(settings, "email_verification_url", "https://accounts.example.test/verify-email")


async def make_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_password_reset_queues_an_encrypted_email_with_the_one_time_link():
    engine, sessions = await make_session()
    async with sessions() as db:
        user = User(email=f"recovery-{uuid.uuid4().hex[:8]}@example.com", full_name="Recovery", password_hash="x")
        db.add(user)
        await db.commit()

        result = await request_password_reset(PasswordResetRequest(email=user.email), db)
        assert result["status"] == "if the account exists, reset instructions were queued"
        assert result["dev_token"] is None
        token = await db.scalar(select(SecurityToken).where(
            SecurityToken.user_id == user.id, SecurityToken.purpose == "password_reset",
        ))
        delivery = await db.scalar(select(SecurityEmailDelivery).where(
            SecurityEmailDelivery.user_id == user.id, SecurityEmailDelivery.purpose == "password_reset",
        ))
        assert token is not None and delivery is not None
        assert token.token_hash not in delivery.payload_ciphertext
        assert "token=" not in delivery.payload_ciphertext
        assert decrypt_tenant_secret(delivery.payload_ciphertext).startswith("https://accounts.example.test/reset-password?token=")
    await engine.dispose()


@pytest.mark.asyncio
async def test_unknown_reset_stays_non_enumerating_and_creates_no_delivery():
    engine, sessions = await make_session()
    async with sessions() as db:
        result = await request_password_reset(
            PasswordResetRequest(email=f"missing-{uuid.uuid4().hex[:8]}@example.com"), db,
        )
        assert result["status"] == "if the account exists, reset instructions were queued"
        assert await db.scalar(select(SecurityEmailDelivery.id)) is None
    await engine.dispose()


@pytest.mark.asyncio
async def test_email_verification_uses_the_same_encrypted_delivery_queue():
    engine, sessions = await make_session()
    async with sessions() as db:
        user = User(email=f"verify-{uuid.uuid4().hex[:8]}@example.test", full_name="Verify", password_hash="x")
        db.add(user)
        await db.commit()

        result = await request_email_verification(SimpleNamespace(user_id=user.id), db)
        assert result["status"] == "verification instructions were queued"
        delivery = await db.scalar(select(SecurityEmailDelivery).where(
            SecurityEmailDelivery.user_id == user.id, SecurityEmailDelivery.purpose == "email_verification",
        ))
        assert delivery is not None
        assert decrypt_tenant_secret(delivery.payload_ciphertext).startswith("https://accounts.example.test/verify-email?token=")
    await engine.dispose()


@pytest.mark.asyncio
async def test_recovery_delivery_worker_decrypts_only_at_send_time(monkeypatch):
    engine, sessions = await make_session()
    async with sessions() as db:
        user = User(email=f"worker-{uuid.uuid4().hex[:8]}@example.com", full_name="Worker", password_hash="x")
        db.add(user)
        await db.commit()
        await request_password_reset(PasswordResetRequest(email=user.email), db)

        observed: dict[str, str] = {}

        async def fake_deliver(**kwargs):
            observed.update({key: str(value) for key, value in kwargs.items()})
            return DeliveryResult("provider-message")

        monkeypatch.setattr(communications, "deliver", fake_deliver)
        monkeypatch.setattr(communications, "_system_email_provider", lambda: "smtp")
        result = await communications._process_security_email_deliveries(db, datetime.now(timezone.utc))
        await db.commit()

        delivery = await db.scalar(select(SecurityEmailDelivery).where(SecurityEmailDelivery.user_id == user.id))
        assert result["sent"] == 1
        assert delivery is not None and delivery.status == "sent"
        assert delivery.provider_message_id == "provider-message"
        assert observed["recipient"] == user.email
        assert "reset your" in observed["message"].lower()
    await engine.dispose()
