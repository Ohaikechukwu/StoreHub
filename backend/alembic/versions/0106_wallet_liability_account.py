"""Give every workspace with a 2300 account the split 2310 wallet liability.

M4 remediation: patient wallet balances previously commingled with net salary
payable in account 2300. New wallet postings go to 2310; historical 2300
balances are intentionally left untouched (no history rewrites) — accountants
may reclass via a reviewed journal in an open period if they choose.
"""
import uuid

import sqlalchemy as sa
from alembic import op

revision = "0106_wallet_liability_account"
down_revision = "0105_journal_line_account_index"
branch_labels = None
depends_on = None

WALLET_CODE = "2310"
SALARY_CODE = "2300"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "accounts" not in inspector.get_table_names():
        return
    accounts = sa.table(
        "accounts",
        sa.column("id"),
        sa.column("tenant_id"),
        sa.column("code"),
        sa.column("name"),
        sa.column("account_type"),
        sa.column("is_system"),
        sa.column("active"),
        sa.column("allow_manual_posting"),
    )
    tenants_with_salary = {
        row[0] for row in bind.execute(sa.text(
            "SELECT DISTINCT tenant_id FROM accounts WHERE code = :code"
        ), {"code": SALARY_CODE}).fetchall()
    }
    tenants_with_wallet = {
        row[0] for row in bind.execute(sa.text(
            "SELECT DISTINCT tenant_id FROM accounts WHERE code = :code"
        ), {"code": WALLET_CODE}).fetchall()
    }
    for tenant_id in sorted(tenants_with_salary - tenants_with_wallet, key=str):
        bind.execute(accounts.insert().values(
            id=uuid.uuid4(), tenant_id=tenant_id, code=WALLET_CODE,
            name="Patient wallet liability", account_type="liability",
            is_system=True, active=True, allow_manual_posting=False,
        ))


def downgrade() -> None:
    # Account rows are part of the chart of accounts; nothing to restore.
    pass
