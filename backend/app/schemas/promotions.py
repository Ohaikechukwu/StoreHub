from datetime import datetime
import uuid
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field

from app.services.promotions import MAX_SCOPE_VALUES, validate_promotion_payload


class PromotionCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    branch_id: uuid.UUID | None = None
    kind: str
    value: Decimal
    scope_type: str
    scope_values: list[str] = Field(min_length=1, max_length=MAX_SCOPE_VALUES)
    starts_at: datetime
    ends_at: datetime | None = None
    active: bool = True

    def model_post_init(self, __context: Any) -> None:
        validate_promotion_payload(self.model_dump())


class PromotionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    branch_id: uuid.UUID | None = None
    kind: str | None = None
    value: Decimal | None = None
    scope_type: str | None = None
    scope_values: list[str] | None = Field(default=None, min_length=1, max_length=MAX_SCOPE_VALUES)
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    active: bool | None = None

    def model_post_init(self, __context: Any) -> None:
        data = {key: value for key, value in self.model_dump().items() if value is not None}
        # Toggles like {"active": false} are valid partial updates; the
        # kind/value/scope rules only apply when a promotion's economics or
        # targeting change.
        core_fields = {"kind", "value", "scope_type", "scope_values", "starts_at", "ends_at"}
        if data.keys() & core_fields:
            merged = {key: value for key, value in data.items()}
            validate_promotion_payload(merged)


class PromotionOut(BaseModel):
    id: uuid.UUID
    name: str
    branch_id: uuid.UUID | None
    kind: str
    value: str
    scope_type: str
    scope_values: list[str]
    starts_at: str
    ends_at: str | None
    active: bool
    is_running: bool


__all__ = ["PromotionCreate", "PromotionOut", "PromotionUpdate"]
