import asyncio
import uuid

from app.core.request_context import clear_audit_context, set_audit_actor
from app.services.audit import audit


class RecordingSession:
    def __init__(self):
        self.records = []

    def add(self, record):
        self.records.append(record)

    async def flush(self):
        return None


def test_audit_event_uses_the_authenticated_request_actor():
    async def run():
        session = RecordingSession()
        tenant_id = uuid.uuid4()
        actor_id = uuid.uuid4()
        set_audit_actor(actor_id)
        event = await audit(session, tenant_id, "customer.updated", "customer", "customer-1",
                            {"name": "Ada"}, "browser-1")
        assert event.actor_id == actor_id
        clear_audit_context()

    asyncio.run(run())
