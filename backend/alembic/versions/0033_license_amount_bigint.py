"""Allow annual plan and payment amounts beyond 32-bit integer limits."""

import sqlalchemy as sa
from alembic import op


revision = "0033_license_amount_bigint"
down_revision = "0032_dashboard_metrics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite INTEGER values are already signed 64-bit, so no physical schema
    # change is needed (and ALTER COLUMN is unsupported).
    if op.get_bind().dialect.name != "sqlite":
        op.alter_column("license_plans", "amount", existing_type=sa.Integer(), type_=sa.BigInteger())
        op.alter_column("license_payments", "amount", existing_type=sa.Integer(), type_=sa.BigInteger())


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        op.alter_column("license_payments", "amount", existing_type=sa.BigInteger(), type_=sa.Integer())
        op.alter_column("license_plans", "amount", existing_type=sa.BigInteger(), type_=sa.Integer())
