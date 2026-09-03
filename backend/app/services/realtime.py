"""Tenant-scoped live-event delivery backed by Redis pub/sub."""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from app.core.config import settings


logger = logging.getLogger(__name__)


def _channel(tenant_id: uuid.UUID, user_id: uuid.UUID) -> str:
    return f"superstore:realtime:{tenant_id}:{user_id}"


async def publish_user_event(tenant_id: uuid.UUID, user_id: uuid.UUID, event_type: str,
                             payload: dict[str, Any] | None = None) -> None:
    """Notify one authenticated user after the database transaction commits."""
    if not settings.redis_url:
        return
    try:
        from redis.asyncio import Redis
        redis = Redis.from_url(settings.redis_url, decode_responses=True)
        try:
            await redis.publish(_channel(tenant_id, user_id), json.dumps({"type": event_type, **(payload or {})}))
        finally:
            await redis.aclose()
    except Exception:
        # A database change is still authoritative. Do not fail care or
        # commerce activity merely because the optional live UI event failed.
        logger.exception("Unable to publish realtime event")


async def user_events(tenant_id: uuid.UUID, user_id: uuid.UUID) -> AsyncIterator[dict[str, Any]]:
    """Yield Redis events and harmless keepalives for one tenant/user pair."""
    if not settings.redis_url:
        while True:
            yield {"type": "heartbeat"}
            await asyncio.sleep(20)
    from redis.asyncio import Redis
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    pubsub = redis.pubsub()
    try:
        await pubsub.subscribe(_channel(tenant_id, user_id))
        yield {"type": "connected"}
        while True:
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=20)
            if not message:
                yield {"type": "heartbeat"}
                continue
            try:
                payload = json.loads(str(message["data"]))
                if isinstance(payload, dict) and isinstance(payload.get("type"), str):
                    yield payload
            except (TypeError, ValueError):
                logger.warning("Discarding malformed realtime event")
    finally:
        try:
            await pubsub.unsubscribe()
            await pubsub.aclose()
        finally:
            await redis.aclose()
