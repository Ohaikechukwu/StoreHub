import uuid
from datetime import date
from decimal import Decimal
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
    # batch_number is optional everywhere: the service assigns a system batch
    # number when it is absent, and an expiry date attaches to it.


class BulkInventoryReceiveItem(BaseModel):
    stock_code: str = Field(min_length=1, max_length=80)
    quantity: Decimal = Field(gt=0)
    unit_cost: Decimal = Field(ge=0)
    batch_number: str | None = Field(default=None, max_length=80)
    expiry_date: date | None = None


class BulkInventoryReceive(BaseModel):
    branch_id: uuid.UUID
    items: list[BulkInventoryReceiveItem] = Field(min_length=1, max_length=12000)
    source_reference: str = Field(min_length=2, max_length=120)
    reason: str = Field(min_length=2, max_length=240)


class StockUpsertItem(BaseModel):
    """One spreadsheet row: receive stock, creating the product if missing.

    An existing product gets a NEW batch at this row's unit cost (existing
    batches keep their own costs) and optional price updates.
    """
    stock_code: str | None = Field(default=None, max_length=80)
    name: str | None = Field(default=None, max_length=200)
    quantity: Decimal = Field(gt=0)
    unit_cost: Decimal = Field(ge=0)
    selling_price: Decimal | None = Field(default=None, ge=0)
    batch_number: str | None = Field(default=None, max_length=80)
    expiry_date: date | None = None

    @model_validator(mode="after")
    def code_or_name(self):
        if not (self.stock_code and self.stock_code.strip()) and not (self.name and self.name.strip()):
            raise ValueError("each row needs a stock code or a product name")
        return self


class StockUpsertRequest(BaseModel):
    branch_id: uuid.UUID
    items: list[StockUpsertItem] = Field(min_length=1, max_length=5000)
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
