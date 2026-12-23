from datetime import date
from decimal import Decimal
import uuid

from pydantic import BaseModel, Field, field_validator


class CustomerCreate(BaseModel):
    name: str = Field(min_length=2, max_length=180)
    phone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=200)
    address: str | None = None
    credit_limit: Decimal | None = Field(default=None, ge=0)


class CustomerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=180)
    phone: str | None = Field(default=None, max_length=40)
    email: str | None = Field(default=None, max_length=200)
    address: str | None = None
    credit_limit: Decimal | None = Field(default=None, ge=0)
    active: bool | None = None


class CustomerNoteCreate(BaseModel):
    body: str = Field(min_length=1, max_length=5000)
    note_type: str = Field(default="general", min_length=2, max_length=40)


class CustomerFollowUpCreate(BaseModel):
    title: str = Field(min_length=2, max_length=240)
    due_date: date | None = None
    assigned_to_user_id: uuid.UUID | None = None


class CustomerFollowUpUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=240)
    due_date: date | None = None
    assigned_to_user_id: uuid.UUID | None = None
    status: str | None = Field(default=None, pattern="^(open|completed|cancelled)$")


class LoyaltyProgramUpdate(BaseModel):
    active: bool
    points_per_currency: Decimal = Field(ge=0, le=1000)
    redemption_value_per_point: Decimal = Field(ge=0, le=1000)
    minimum_redemption_points: int = Field(default=0, ge=0, le=1_000_000)
    expiry_days: int | None = Field(default=None, ge=1, le=3650)


class LoyaltyAdjustmentCreate(BaseModel):
    points: Decimal = Field(ge=-1_000_000, le=1_000_000)
    note: str = Field(min_length=2, max_length=240)

    @field_validator("points")
    @classmethod
    def points_must_change_balance(cls, value: Decimal) -> Decimal:
        if value == 0:
            raise ValueError("points must not be zero")
        return value


class TaxRateCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    rate: Decimal = Field(ge=0, le=100)


class ExpenseCreate(BaseModel):
    branch_id: uuid.UUID | None = None
    category: str = Field(min_length=2, max_length=80)
    description: str = Field(min_length=2, max_length=240)
    amount: Decimal = Field(gt=0)
    tax_amount: Decimal = Field(default=0, ge=0)
    payment_method: str = Field(default="cash", max_length=30)
