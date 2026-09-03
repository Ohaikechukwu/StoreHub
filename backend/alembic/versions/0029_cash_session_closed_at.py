"""Record the time a POS terminal session is closed."""

import sqlalchemy as sa

from alembic import op


revision = "0029_cash_session_closed_at"
down_revision = "0028_user_permissions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cash_sessions", sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))
    # Historical sessions did not store an explicit closing time. Their last
    # update is the closest reliable timestamp because closing is the only
    # operation that updates an existing session.
    op.execute("UPDATE cash_sessions SET closed_at = updated_at WHERE status = 'closed' AND closed_at IS NULL")


def downgrade() -> None:
    op.drop_column("cash_sessions", "closed_at")
