"""Deliver queued patient communications through approved deployment adapters."""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select

from app.db.session import SessionLocal
from app.models.hospital import PatientCommunication
from app.models.organization import TenantSettings
from app.models.security import SecurityEmailDelivery
from app.models.user import User
from app.services.communication_delivery import DeliveryError, configured_provider, deliver
from app.services.tenant_secret_crypto import decrypt_tenant_secret


MAX_RETRIES = 5
POLL_SECONDS = 30
logger = logging.getLogger(__name__)


def _retry_delay(retry_count: int) -> timedelta:
    """Bounded exponential backoff: 30s, 60s, 2m, 4m, then 8m."""
    return timedelta(seconds=min(30 * (2 ** max(retry_count - 1, 0)), 8 * 60))


async def process_once(tenant_id: uuid.UUID | None = None) -> dict[str, int]:
    """Deliver due messages and retain a safe retry schedule in the database."""
    now = datetime.now(timezone.utc)
    async with SessionLocal() as db:
        filters = [PatientCommunication.status == "queued", or_(
            PatientCommunication.next_attempt_at.is_(None),
            PatientCommunication.next_attempt_at <= now,
        )]
        if tenant_id:
            filters.append(PatientCommunication.tenant_id == tenant_id)
        rows = (await db.scalars(
            select(PatientCommunication).where(*filters)
            .order_by(PatientCommunication.created_at).limit(100)
        )).all()
        tenant_settings: dict[uuid.UUID, dict] = {}
        result = {"processed": 0, "sent": 0, "failed": 0, "retrying": 0}
        for row in rows:
            result["processed"] += 1
            row.retry_count += 1
            row.last_attempt_at = now
            if row.channel == "in_app":
                row.status = "sent"
                row.sent_at = now
                row.next_attempt_at = None
                row.failure_reason = None
                result["sent"] += 1
                continue

            if row.tenant_id not in tenant_settings:
                saved = await db.scalar(select(TenantSettings).where(TenantSettings.tenant_id == row.tenant_id))
                tenant_settings[row.tenant_id] = (saved.feature_flags or {}).get("communications", {}) if saved else {}
            communication_settings = tenant_settings[row.tenant_id]
            provider = configured_provider(row.channel, communication_settings)
            try:
                delivered = await deliver(
                    channel=row.channel, provider=provider, recipient=row.recipient,
                    message=row.message, communication_type=row.communication_type,
                    sender_name=communication_settings.get("sender_name"),
                    reply_to_email=communication_settings.get("sender_email"),
                )
            except DeliveryError as exc:
                row.failure_reason = str(exc)[:1000]
                if exc.permanent or row.retry_count >= MAX_RETRIES:
                    row.status = "failed"
                    row.next_attempt_at = None
                    result["failed"] += 1
                else:
                    row.next_attempt_at = now + _retry_delay(row.retry_count)
                    result["retrying"] += 1
                continue
            except Exception:
                # An adapter bug must not terminate the worker and strand the
                # rest of the queue.  Keep technical detail in worker logs,
                # not in a patient-visible communication record.
                logger.exception("Unexpected communication delivery error", extra={"communication_id": str(row.id)})
                row.failure_reason = "temporary delivery service error"
                if row.retry_count >= MAX_RETRIES:
                    row.status = "failed"
                    row.next_attempt_at = None
                    result["failed"] += 1
                else:
                    row.next_attempt_at = now + _retry_delay(row.retry_count)
                    result["retrying"] += 1
                continue
            row.status = "sent"
            row.sent_at = now
            row.next_attempt_at = None
            row.failure_reason = None
            row.provider_message_id = delivered.provider_message_id
            # Provider acceptance is not the same as handset delivery. A
            # callback-capable provider may later update this to delivered.
            row.delivery_status = "accepted"
            result["sent"] += 1
        await db.commit()
        if tenant_id is None:
            security_result = await _process_security_email_deliveries(db, now)
            for key, value in security_result.items():
                result[key] = result.get(key, 0) + value
            await db.commit()
        return result


def _system_email_provider() -> str:
    """Recovery delivery uses deployment credentials, never tenant settings."""
    from app.services.communication_delivery import provider_is_available
    if provider_is_available("smtp"):
        return "smtp"
    if provider_is_available("sendgrid"):
        return "sendgrid"
    return "none"


async def _process_security_email_deliveries(db, now: datetime) -> dict[str, int]:
    """Deliver recovery mail after its token record and queue row committed."""
    rows = (await db.execute(
        select(SecurityEmailDelivery, User)
        .join(User, User.id == SecurityEmailDelivery.user_id)
        .where(
            SecurityEmailDelivery.status == "queued",
            or_(SecurityEmailDelivery.next_attempt_at.is_(None), SecurityEmailDelivery.next_attempt_at <= now),
        )
        .order_by(SecurityEmailDelivery.created_at)
        .limit(100)
    )).all()
    result = {"processed": 0, "sent": 0, "failed": 0, "retrying": 0}
    provider = _system_email_provider()
    for row, user in rows:
        result["processed"] += 1
        row.retry_count += 1
        row.last_attempt_at = now
        try:
            url = decrypt_tenant_secret(row.payload_ciphertext)
            if not url:
                raise DeliveryError("recovery message could not be decrypted", permanent=True)
            message = _security_email_message(row.purpose, url)
            delivered = await deliver(
                channel="email", provider=provider, recipient=user.email, message=message,
                communication_type=row.purpose, sender_name="Superstore Health Suite",
            )
        except DeliveryError as exc:
            row.failure_reason = str(exc)[:1000]
            if exc.permanent or row.retry_count >= MAX_RETRIES:
                row.status = "failed"
                row.next_attempt_at = None
                result["failed"] += 1
            else:
                row.next_attempt_at = now + _retry_delay(row.retry_count)
                result["retrying"] += 1
            continue
        except Exception:
            logger.exception("Unexpected recovery email delivery error", extra={"delivery_id": str(row.id)})
            row.failure_reason = "temporary delivery service error"
            if row.retry_count >= MAX_RETRIES:
                row.status = "failed"
                row.next_attempt_at = None
                result["failed"] += 1
            else:
                row.next_attempt_at = now + _retry_delay(row.retry_count)
                result["retrying"] += 1
            continue
        row.status = "sent"
        row.sent_at = now
        row.next_attempt_at = None
        row.failure_reason = None
        row.provider_message_id = delivered.provider_message_id
        result["sent"] += 1
    return result


def _security_email_message(purpose: str, url: str) -> str:
    if purpose == "password_reset":
        return (
            "Use this one-time link to reset your Superstore Health Suite password. "
            "It expires in one hour. If you did not request this, you can ignore this email.\n\n"
            f"{url}"
        )
    return (
        "Use this one-time link to verify your Superstore Health Suite email address. "
        "If you did not request this, you can ignore this email.\n\n"
        f"{url}"
    )


async def run() -> None:
    logger.info("communications worker started")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_name in ("SIGINT", "SIGTERM"):
        try:
            import signal
            loop.add_signal_handler(getattr(signal, signal_name), stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    while not stop.is_set():
        try:
            await process_once()
        except Exception:
            # A DB-level failure (connection blip, serialization conflict) must
            # not kill the loop and strand the whole queue.
            logger.exception("communications worker batch failed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
        except asyncio.TimeoutError:
            pass
    logger.info("communications worker stopped")


if __name__ == "__main__":
    asyncio.run(run())
