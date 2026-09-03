"""Record POS work periods for scheduled terminal-session closure."""

import sqlalchemy as sa

from alembic import op


revision = "0031_contacts_work_period"
down_revision = "0030_pos_checkout_safety"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cash_sessions", sa.Column("work_period_started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("cash_sessions", sa.Column("work_period_ends_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("cash_sessions", sa.Column("closure_reason", sa.String(length=40), nullable=True))
    op.create_index("ix_cash_sessions_work_period_ends_at", "cash_sessions", ["work_period_ends_at"])


def downgrade() -> None:
    op.drop_index("ix_cash_sessions_work_period_ends_at", table_name="cash_sessions")
    op.drop_column("cash_sessions", "closure_reason")
    op.drop_column("cash_sessions", "work_period_ends_at")
    op.drop_column("cash_sessions", "work_period_started_at")
