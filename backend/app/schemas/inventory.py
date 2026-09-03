from decimal import Decimal
import uuid
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class InventoryReceive(BaseModel):
    branch_id: uuid.UUID
    product_id: uuid.UUID
    quantity: Decimal = Field(gt=0)
    batch_number: str | None = None
    expiry_date: date | None = None
    unit_cost: Decimal | None = Field(default=None, ge=0)
    source_reference: str = Field(min_length=2, max_length=120)
    reason: str = Field(min_length=2, max_length=240)
    receipt_type: Literal["opening_balance", "adjustment", "donation"] = "adjustment"

    @model_validator(mode="after")
    def expiry_requires_batch(self):
        if self.expiry_date and not self.batch_number:
            raise ValueError("batch_number is required when expiry_date is supplied")
        return self


class BulkInventoryReceiveItem(BaseModel):
    stock_code: str = Field(min_length=1, max_length=80)
    quantity: Decimal = Field(gt=0)
    unit_cost: Decimal = Field(ge=0)
    batch_number: str | None = Field(default=None, max_length=80)
    expiry_date: date | None = None

    @model_validator(mode="after")
    def expiry_requires_batch(self):
        if self.expiry_date and not self.batch_number:
            raise ValueError("batch_number is required when expiry_date is supplied")
        return self


class BulkInventoryReceive(BaseModel):
    branch_id: uuid.UUID
    items: list[BulkInventoryReceiveItem] = Field(min_length=1, max_length=12000)
    source_reference: str = Field(min_length=2, max_length=120)
    reason: str = Field(min_length=2, max_length=240)


class InventoryTransferLine(BaseModel):
    product_id: uuid.UUID
    quantity: Decimal = Field(gt=0)
    batch_number: str | None = None
    expiry_date: date | None = None
    unit_cost: Decimal | None = Field(default=None, ge=0)


class InventoryTransfer(BaseModel):
    source_branch_id: uuid.UUID
    destination_branch_id: uuid.UUID
    lines: list[InventoryTransferLine] = Field(min_length=1, max_length=500)
    reference: str | None = None


class StockCountLine(BaseModel):
    product_id: uuid.UUID
    counted_quantity: Decimal = Field(ge=0)


class StockCountCreate(BaseModel):
    branch_id: uuid.UUID
    lines: list[StockCountLine] = Field(min_length=1, max_length=1000)
    notes: str | None = None


class InventoryWriteOffCreate(BaseModel):
    branch_id: uuid.UUID
    product_id: uuid.UUID
    batch_number: str = Field(min_length=1, max_length=80)
    quantity: Decimal = Field(gt=0)
    reason: str = Field(min_length=2, max_length=240)
    condition: Literal["expired", "damaged", "lost"] = "expired"
