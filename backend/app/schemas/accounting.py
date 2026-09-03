import uuid
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field


class AccountCreate(BaseModel):
    code: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=2, max_length=160)
    account_type: str = Field(min_length=2, max_length=30)


class JournalLineCreate(BaseModel):
    account_id: uuid.UUID
    debit: Decimal = Field(default=0, ge=0)
    credit: Decimal = Field(default=0, ge=0)


class JournalCreate(BaseModel):
    reference_type: str = Field(min_length=2, max_length=40)
    reference_id: uuid.UUID | None = None
    description: str = Field(min_length=2, max_length=240)
    lines: list[JournalLineCreate] = Field(min_length=2, max_length=100)
    period_id: uuid.UUID | None = None
    entry_date: date | None = None
    # Manual journals always enter an independent approval workflow. The field
    # remains for backwards-compatible clients but cannot bypass that control.
    requires_approval: bool = True


class FiscalPeriodCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    starts_on: date
    ends_on: date


class FiscalPeriodClose(BaseModel):
    closing_note: str = Field(min_length=2, max_length=240)


class JournalReversalCreate(BaseModel):
    reason: str = Field(min_length=2, max_length=240)


class LedgerDocumentCreate(BaseModel):
    reference: str = Field(min_length=2, max_length=80)
    description: str = Field(min_length=2, max_length=240)
    amount: Decimal = Field(gt=0)
    supplier_id: uuid.UUID | None = None
    customer_id: uuid.UUID | None = None


class LedgerSettlementCreate(BaseModel):
    amount: Decimal = Field(gt=0)
    settled_on: date
    payment_account_id: uuid.UUID
    reference: str = Field(min_length=2, max_length=120)


class BankStatementCreate(BaseModel):
    account_id: uuid.UUID
    statement_date: date
    opening_balance: Decimal
    closing_balance: Decimal


class BankStatementLineCreate(BaseModel):
    transaction_date: date
    reference: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=240)
    amount: Decimal


class BudgetLineCreate(BaseModel):
    account_id: uuid.UUID
    department: str | None = Field(default=None, max_length=120)
    amount: Decimal = Field(gt=0)


class BudgetCreate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    starts_on: date
    ends_on: date
    lines: list[BudgetLineCreate] = Field(min_length=1, max_length=1000)
