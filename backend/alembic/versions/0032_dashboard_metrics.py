"""Add stable dashboard reporting fields."""

import sqlalchemy as sa
from alembic import op


revision = "0032_dashboard_metrics"
down_revision = "0031_contacts_work_period"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tenant_settings",
        sa.Column("timezone", sa.String(length=64), nullable=False, server_default="Africa/Lagos"),
    )
    # SQLite cannot drop a column default with ALTER TABLE. Keeping this
    # default locally is equivalent to the application default and makes the
    # migration portable; PostgreSQL retains the stricter schema behaviour.
    if op.get_bind().dialect.name != "sqlite":
        op.alter_column("tenant_settings", "timezone", server_default=None)
    op.add_column("sale_lines", sa.Column("unit_cost", sa.Numeric(14, 2), nullable=True))
    op.add_column("sale_return_lines", sa.Column("unit_cost", sa.Numeric(14, 2), nullable=True))


def downgrade() -> None:
    op.drop_column("sale_return_lines", "unit_cost")
    op.drop_column("sale_lines", "unit_cost")
    op.drop_column("tenant_settings", "timezone")
