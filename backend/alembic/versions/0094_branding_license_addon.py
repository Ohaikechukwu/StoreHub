"""Add paid tenant branding entitlements to annual plans."""

import sqlalchemy as sa

from alembic import op


revision = "0094_branding_license_addon"
down_revision = "0093_internal_direct_messages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # batch mode keeps this migration valid for local SQLite development while
    # PostgreSQL executes it without table recreation.
    with op.batch_alter_table("license_plans") as batch:
        batch.add_column(sa.Column("branding_available", sa.Boolean(), nullable=False,
                                   server_default=sa.false()))
        batch.add_column(sa.Column("branding_addon_amount", sa.BigInteger(), nullable=False,
                                   server_default="0"))
    with op.batch_alter_table("tenants") as batch:
        batch.add_column(sa.Column("branding_licensed", sa.Boolean(), nullable=False,
                                   server_default=sa.false()))
        batch.add_column(sa.Column("branding_license_expires_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("tenants") as batch:
        batch.drop_column("branding_license_expires_at")
        batch.drop_column("branding_licensed")
    with op.batch_alter_table("license_plans") as batch:
        batch.drop_column("branding_addon_amount")
        batch.drop_column("branding_available")
