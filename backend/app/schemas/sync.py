import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field


class SyncCommandIn(BaseModel):
    command_id: str = Field(min_length=8, max_length=100)
    device_id: str = Field(min_length=1, max_length=100)
    command_type: Literal["inventory.adjust", "inventory.receive", "inventory.transfer", "inventory.count",
                         "purchasing.create", "purchasing.approve", "purchasing.receive", "sale.create"]
    payload: dict[str, Any]


class SyncPushRequest(BaseModel):
    tenant_id: uuid.UUID
    commands: list[SyncCommandIn] = Field(max_length=100)


class SyncCommandResult(BaseModel):
    command_id: str
    status: Literal["accepted", "duplicate", "pending", "retrying", "conflict", "failed", "dead_letter"]
    result: dict[str, Any] | None = None
    error: str | None = None


class DeviceRegister(BaseModel):
    device_id: str = Field(min_length=3, max_length=120)
    name: str = Field(min_length=2, max_length=160)
    platform: str = Field(default="web", min_length=2, max_length=40)


class ConflictResolution(BaseModel):
    resolution: Literal["retry", "reject"]
    payload: dict[str, Any] | None = None
