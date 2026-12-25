import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class StoreNodeCreate(BaseModel):
    tenant_id: uuid.UUID
    name: str = Field(min_length=2, max_length=160)
    branch_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)


class EdgeMessageIn(BaseModel):
    message_id: uuid.UUID
    origin_sequence: int = Field(ge=1)
    message_type: str = Field(min_length=3, max_length=100)
    payload: dict[str, Any]
    occurred_at: datetime


class EdgeSyncExchangeRequest(BaseModel):
    last_remote_sequence: int = Field(default=0, ge=0)
    messages: list[EdgeMessageIn] = Field(default_factory=list, max_length=100)


class EdgeHealthReport(BaseModel):
    app_version: str = Field(min_length=1, max_length=80)
    database_ready: bool
    bootstrap_complete: bool = False
    disk_free_bytes: int = Field(ge=0)
    pending_outbox_count: int = Field(ge=0)
    failed_outbox_count: int = Field(default=0, ge=0)
    oldest_pending_seconds: int | None = Field(default=None, ge=0)


class EdgeBackupManifest(BaseModel):
    object_key: str = Field(min_length=3, max_length=500)
    sha256: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    size_bytes: int = Field(gt=0)
    outbox_through_sequence: int = Field(ge=0)
    completed_at: datetime


class EdgeBackupUploadRequest(BaseModel):
    sha256: str = Field(pattern=r"^[a-fA-F0-9]{64}$")
    size_bytes: int = Field(gt=0)
    outbox_through_sequence: int = Field(ge=0)


class StoreNodeReleaseCreate(BaseModel):
    version: str = Field(min_length=1, max_length=80)
    image_ref: str = Field(min_length=20, max_length=500)
    release_notes: str | None = Field(default=None, max_length=10000)


class StoreNodeReleaseAssign(BaseModel):
    node_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)


class StoreNodeReleaseAcknowledge(BaseModel):
    release_id: uuid.UUID
    status: str = Field(pattern="^(staged|applied|failed)$")
    error: str | None = Field(default=None, max_length=1000)
