import json
import uuid
from typing import Iterable

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.security import ClinicalAccessEvent


async def record_clinical_access(db: AsyncSession, tenant_id: uuid.UUID, patient_id: uuid.UUID,
                                 actor_id: uuid.UUID, action: str, purpose: str | None = None,
                                 fields: Iterable[str] = (), ip_address: str | None = None):
    event = ClinicalAccessEvent(tenant_id=tenant_id, patient_id=patient_id, actor_id=actor_id,
                                action=action, purpose=purpose, ip_address=ip_address,
                                fields_accessed=json.dumps(sorted(set(fields))))
    db.add(event)
    await db.flush()
    return event
