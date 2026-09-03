import uuid
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, Field, model_validator


class NigerianPayrollPolicyCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    effective_from: date
    effective_to: date | None = None
    paye_brackets: list[dict] = Field(min_length=1, max_length=12)
    consolidated_relief_fixed: Decimal = Field(default=Decimal("200000"), ge=0)
    consolidated_relief_rate: Decimal = Field(default=Decimal("0.20"), ge=0, le=1)
    consolidated_relief_minimum_rate: Decimal = Field(default=Decimal("0.01"), ge=0, le=1)
    minimum_tax_rate: Decimal = Field(default=Decimal("0.01"), ge=0, le=1)
    minimum_tax_threshold: Decimal = Field(default=Decimal("300000"), ge=0)
    pension_employee_rate: Decimal = Field(default=Decimal("0.08"), ge=0, le=1)
    pension_employer_rate: Decimal = Field(default=Decimal("0.10"), ge=0, le=1)
    nhf_rate: Decimal = Field(default=Decimal("0.025"), ge=0, le=1)
    nsitf_employer_rate: Decimal = Field(default=Decimal("0.01"), ge=0, le=1)
    remittance_days_paye: int = Field(default=10, ge=1, le=90)
    remittance_days_pension: int = Field(default=7, ge=1, le=90)
    remittance_days_nhf: int = Field(default=30, ge=1, le=90)

    @model_validator(mode="after")
    def valid_period_and_brackets(self):
        if self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("policy end date cannot be before its effective date")
        previous = Decimal("0")
        for bracket in self.paye_brackets:
            try:
                rate = Decimal(str(bracket["rate"]))
                upper = bracket.get("up_to")
                upper_value = Decimal(str(upper)) if upper is not None else None
            except (KeyError, ArithmeticError, ValueError) as error:
                raise ValueError("each PAYE bracket needs a numeric rate and optional up_to") from error
            if rate < 0 or rate > 1 or (upper_value is not None and upper_value <= previous):
                raise ValueError("PAYE brackets must be ascending with rates from 0 to 1")
            if upper_value is not None:
                previous = upper_value
        return self


class EmployeeCompensationCreate(BaseModel):
    employee_id: uuid.UUID
    effective_from: date
    effective_to: date | None = None
    basic_salary: Decimal = Field(gt=0)
    housing_allowance: Decimal = Field(default=0, ge=0)
    transport_allowance: Decimal = Field(default=0, ge=0)
    other_allowances: Decimal = Field(default=0, ge=0)
    pension_enrolled: bool = True
    nhf_enrolled: bool = True
    nsitf_applicable: bool = True
    pension_rsa_pin: str | None = Field(default=None, max_length=80)
    pension_pfa: str | None = Field(default=None, max_length=160)
    nhf_number: str | None = Field(default=None, max_length=80)

    @model_validator(mode="after")
    def valid_period(self):
        if self.effective_to and self.effective_to < self.effective_from:
            raise ValueError("compensation end date cannot be before its effective date")
        return self


class EmployeeLoanCreate(BaseModel):
    employee_id: uuid.UUID
    purpose: str = Field(min_length=2, max_length=240)
    principal: Decimal = Field(gt=0)
    annual_interest_rate: Decimal = Field(default=0, ge=0, le=1)
    first_repayment_on: date
    term_months: int = Field(ge=1, le=120)


class EmployeeLoanIssue(BaseModel):
    issued_on: date
    disbursement_account_id: uuid.UUID
    reference: str = Field(min_length=2, max_length=120)


class PayrollRunCreate(BaseModel):
    period_start: date
    period_end: date
    payment_date: date

    @model_validator(mode="after")
    def valid_period(self):
        if self.period_end < self.period_start:
            raise ValueError("payroll period end cannot be before its start")
        if self.payment_date < self.period_end:
            raise ValueError("payment date cannot be before the payroll period ends")
        return self


class PayrollPaymentCreate(BaseModel):
    payment_account_id: uuid.UUID
    paid_on: date
    reference: str = Field(min_length=2, max_length=120)


class PayrollRemittancePaymentCreate(BaseModel):
    payment_account_id: uuid.UUID
    paid_on: date
    reference: str = Field(min_length=2, max_length=120)


class JournalReversalCreate(BaseModel):
    reason: str = Field(min_length=2, max_length=240)
