"""Harden the ledger and add Nigerian payroll, remittances, and staff loans."""

import sqlalchemy as sa
from alembic import op

from app import models as _models  # noqa: F401
from app.models.base import Base


revision = "0040_robust_accounting_and_nigeria_payroll"
down_revision = "0039_purchase_delivery_reference"
branch_labels = None
depends_on = None


def _has_column(table: str, column: str) -> bool:
    return column in {item["name"] for item in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    # Core safeguards are additive, so historic postings retain their original
    # timestamps and remain reportable. New payroll/ledger postings use every
    # new field and carry stronger constraints.
    with op.batch_alter_table("accounts") as batch:
        if not _has_column("accounts", "is_system"):
            batch.add_column(sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.false()))
        if not _has_column("accounts", "active"):
            batch.add_column(sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()))
        if not _has_column("accounts", "allow_manual_posting"):
            batch.add_column(sa.Column("allow_manual_posting", sa.Boolean(), nullable=False, server_default=sa.true()))
    if op.get_bind().dialect.name != "sqlite":
        op.create_unique_constraint("uq_accounts_tenant_code", "accounts", ["tenant_id", "code"])
    else:
        with op.batch_alter_table("accounts") as batch:
            batch.create_unique_constraint("uq_accounts_tenant_code", ["tenant_id", "code"])

    with op.batch_alter_table("journal_entries") as batch:
        if not _has_column("journal_entries", "entry_date"):
            batch.add_column(sa.Column("entry_date", sa.Date(), nullable=True))
        if not _has_column("journal_entries", "posted_at"):
            batch.add_column(sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True))
        if not _has_column("journal_entries", "created_by_user_id"):
            batch.add_column(sa.Column("created_by_user_id", sa.Uuid(), nullable=True))
        if not _has_column("journal_entries", "reversal_of_id"):
            batch.add_column(sa.Column("reversal_of_id", sa.Uuid(), nullable=True))
        if not _has_column("journal_entries", "reversed_by_id"):
            batch.add_column(sa.Column("reversed_by_id", sa.Uuid(), nullable=True))
        if not _has_column("journal_entries", "reversal_reason"):
            batch.add_column(sa.Column("reversal_reason", sa.Text(), nullable=True))
    if op.get_bind().dialect.name != "sqlite":
        op.create_index("ix_journal_entries_entry_date", "journal_entries", ["entry_date"])
        op.create_foreign_key("fk_journal_entries_created_by", "journal_entries", "users",
                              ["created_by_user_id"], ["id"])
        op.create_foreign_key("fk_journal_entries_reversal_of", "journal_entries", "journal_entries",
                              ["reversal_of_id"], ["id"])
        op.create_foreign_key("fk_journal_entries_reversed_by", "journal_entries", "journal_entries",
                              ["reversed_by_id"], ["id"])
        op.create_check_constraint("ck_journal_line_nonnegative", "journal_lines", "debit >= 0 AND credit >= 0")
        op.create_check_constraint("ck_journal_line_one_sided", "journal_lines", "(debit = 0) <> (credit = 0)")
    else:
        with op.batch_alter_table("journal_lines") as batch:
            batch.create_check_constraint("ck_journal_line_nonnegative", "debit >= 0 AND credit >= 0")
            batch.create_check_constraint("ck_journal_line_one_sided", "(debit = 0) <> (credit = 0)")

    with op.batch_alter_table("fiscal_periods") as batch:
        if not _has_column("fiscal_periods", "closed_at"):
            batch.add_column(sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))
        if not _has_column("fiscal_periods", "closed_by_user_id"):
            batch.add_column(sa.Column("closed_by_user_id", sa.Uuid(), nullable=True))
    if op.get_bind().dialect.name != "sqlite":
        op.create_foreign_key("fk_fiscal_periods_closed_by", "fiscal_periods", "users",
                              ["closed_by_user_id"], ["id"])

    connection = op.get_bind()
    for name in (
        "nigerian_payroll_policies", "employee_compensations", "employee_loans", "payroll_runs",
        "payroll_run_lines", "employee_loan_installments", "payroll_remittances",
    ):
        if not sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].create(connection)


def downgrade() -> None:
    connection = op.get_bind()
    for name in (
        "payroll_remittances", "employee_loan_installments", "payroll_run_lines", "payroll_runs",
        "employee_loans", "employee_compensations", "nigerian_payroll_policies",
    ):
        if sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].drop(connection)
    if connection.dialect.name != "sqlite":
        op.drop_constraint("fk_fiscal_periods_closed_by", "fiscal_periods", type_="foreignkey")
    with op.batch_alter_table("fiscal_periods") as batch:
        batch.drop_column("closed_by_user_id")
        batch.drop_column("closed_at")
    if connection.dialect.name != "sqlite":
        op.drop_constraint("ck_journal_line_one_sided", "journal_lines", type_="check")
        op.drop_constraint("ck_journal_line_nonnegative", "journal_lines", type_="check")
        op.drop_constraint("fk_journal_entries_reversed_by", "journal_entries", type_="foreignkey")
        op.drop_constraint("fk_journal_entries_reversal_of", "journal_entries", type_="foreignkey")
        op.drop_constraint("fk_journal_entries_created_by", "journal_entries", type_="foreignkey")
        op.drop_index("ix_journal_entries_entry_date", table_name="journal_entries")
    with op.batch_alter_table("journal_entries") as batch:
        batch.drop_column("reversal_reason")
        batch.drop_column("reversed_by_id")
        batch.drop_column("reversal_of_id")
        batch.drop_column("created_by_user_id")
        batch.drop_column("posted_at")
        batch.drop_column("entry_date")
    if connection.dialect.name != "sqlite":
        op.drop_constraint("uq_accounts_tenant_code", "accounts", type_="unique")
    with op.batch_alter_table("accounts") as batch:
        batch.drop_column("allow_manual_posting")
        batch.drop_column("active")
        batch.drop_column("is_system")
