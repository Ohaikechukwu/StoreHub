"""Add platform tenant lifecycle state."""

from alembic import op
import sqlalchemy as sa

revision = "0011_platform_tenant_lifecycle"
down_revision = "0010_pharmacy_billing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("tenants")}
    if "active" not in columns:
        op.add_column("tenants", sa.Column("active", sa.Boolean(), nullable=False,
                                            server_default=sa.true()))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("tenants")}
    if "active" in columns:
        op.drop_column("tenants", "active")
