"""Payroll, statutory-remittance, and employee-loan records.

Payroll uses immutable run lines as the source of each payslip.  Rates belong
to an effective-dated policy, so a statutory change is configured and audited
instead of rewriting history or requiring a code deployment.
"""

import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import Boolean, Date, ForeignKey, JSON, Numeric, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, UUIDAuditMixin


class NigerianPayrollPolicy(UUIDAuditMixin, Base):
    __tablename__ = "nigerian_payroll_policies"

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    effective_from: Mapped[date] = mapped_column(Date, index=True)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    currency: Mapped[str] = mapped_column(String(3), default="NGN")
    # The bracket array is JSON because tax legislation changes independently
    # of application releases: [{"up_to": 300000, "rate": 0.07}, ...].
    paye_brackets: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    consolidated_relief_fixed: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    consolidated_relief_rate: Mapped[Decimal] = mapped_column(Numeric(8, 5), default=0)
    consolidated_relief_minimum_rate: Mapped[Decimal] = mapped_column(Numeric(8, 5), default=0)
    minimum_tax_rate: Mapped[Decimal] = mapped_column(Numeric(8, 5), default=0)
    minimum_tax_threshold: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    pension_employee_rate: Mapped[Decimal] = mapped_column(Numeric(8, 5), default=Decimal("0.08"))
    pension_employer_rate: Mapped[Decimal] = mapped_column(Numeric(8, 5), default=Decimal("0.10"))
    nhf_rate: Mapped[Decimal] = mapped_column(Numeric(8, 5), default=Decimal("0.025"))
    nsitf_employer_rate: Mapped[Decimal] = mapped_column(Numeric(8, 5), default=Decimal("0.01"))
    remittance_days_paye: Mapped[int] = mapped_column(default=10)
    remittance_days_pension: Mapped[int] = mapped_column(default=7)
    remittance_days_nhf: Mapped[int] = mapped_column(default=30)

    __table_args__ = (UniqueConstraint("tenant_id", "name", "effective_from",
                                       name="uq_payroll_policy_tenant_effective"),)


class EmployeeCompensation(UUIDAuditMixin, Base):
    __tablename__ = "employee_compensations"

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    employee_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("employees.id"), index=True)
    effective_from: Mapped[date] = mapped_column(Date, index=True)
    effective_to: Mapped[date | None] = mapped_column(Date, nullable=True)
    basic_salary: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    housing_allowance: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    transport_allowance: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    other_allowances: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    pension_enrolled: Mapped[bool] = mapped_column(Boolean, default=True)
    nhf_enrolled: Mapped[bool] = mapped_column(Boolean, default=True)
    nsitf_applicable: Mapped[bool] = mapped_column(Boolean, default=True)
    # Identifiers are stored without banking credentials and are useful in
    # remittance schedules and employee records.
    pension_rsa_pin: Mapped[str | None] = mapped_column(String(80), nullable=True)
    pension_pfa: Mapped[str | None] = mapped_column(String(160), nullable=True)
    nhf_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)

    __table_args__ = (UniqueConstraint("tenant_id", "employee_id", "effective_from",
                                       name="uq_employee_compensation_effective"),)


class EmployeeLoan(UUIDAuditMixin, Base):
    __tablename__ = "employee_loans"

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    employee_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("employees.id"), index=True)
    loan_number: Mapped[str] = mapped_column(String(80))
    purpose: Mapped[str] = mapped_column(String(240))
    principal: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    annual_interest_rate: Mapped[Decimal] = mapped_column(Numeric(8, 5), default=0)
    issued_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    first_repayment_on: Mapped[date] = mapped_column(Date)
    term_months: Mapped[int] = mapped_column()
    installment_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    outstanding_principal: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    status: Mapped[str] = mapped_column(String(24), default="draft")
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    issued_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("journal_entries.id"), nullable=True)

    __table_args__ = (UniqueConstraint("tenant_id", "loan_number", name="uq_employee_loan_number"),)


class EmployeeLoanInstallment(UUIDAuditMixin, Base):
    __tablename__ = "employee_loan_installments"

    loan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("employee_loans.id"), index=True)
    installment_number: Mapped[int] = mapped_column()
    due_on: Mapped[date] = mapped_column(Date, index=True)
    opening_principal: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    principal_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    interest_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    paid_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    status: Mapped[str] = mapped_column(String(24), default="due")
    payroll_run_line_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("payroll_run_lines.id"), nullable=True)

    __table_args__ = (UniqueConstraint("loan_id", "installment_number", name="uq_employee_loan_installment"),)


class PayrollRun(UUIDAuditMixin, Base):
    __tablename__ = "payroll_runs"

    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenants.id"), index=True)
    run_number: Mapped[str] = mapped_column(String(80))
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    payment_date: Mapped[date] = mapped_column(Date)
    policy_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("nigerian_payroll_policies.id"))
    status: Mapped[str] = mapped_column(String(24), default="draft")
    gross_pay: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    net_pay: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    employer_cost: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    created_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approved_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    posted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("journal_entries.id"), nullable=True)
    payment_journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("journal_entries.id"), nullable=True)

    __table_args__ = (UniqueConstraint("tenant_id", "run_number", name="uq_payroll_run_number"),
                      UniqueConstraint("tenant_id", "period_start", "period_end", name="uq_payroll_period"),)


class PayrollRunLine(UUIDAuditMixin, Base):
    __tablename__ = "payroll_run_lines"

    payroll_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("payroll_runs.id"), index=True)
    employee_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("employees.id"), index=True)
    compensation_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("employee_compensations.id"))
    gross_pay: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    pension_employee: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    pension_employer: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    nhf: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    nsitf_employer: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    paye: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    loan_principal: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    loan_interest: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=0)
    net_pay: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    breakdown: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    __table_args__ = (UniqueConstraint("payroll_run_id", "employee_id", name="uq_payroll_run_employee"),)


class PayrollRemittance(UUIDAuditMixin, Base):
    __tablename__ = "payroll_remittances"

    payroll_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("payroll_runs.id"), index=True)
    remittance_type: Mapped[str] = mapped_column(String(32))
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    due_on: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(24), default="due")
    paid_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    payment_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    journal_entry_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("journal_entries.id"), nullable=True)

    __table_args__ = (UniqueConstraint("payroll_run_id", "remittance_type", name="uq_payroll_remittance_type"),)
