"""Add a tenant-level cloud and store-node operating mode."""

import sqlalchemy as sa

from alembic import op


revision = "0095_tenant_operating_mode"
down_revision = "0094_branding_license_addon"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Batch mode also supports the local SQLite developer database.
    with op.batch_alter_table("tenants") as batch:
        batch.add_column(sa.Column("operating_mode", sa.String(length=20), nullable=False,
                                   server_default="online"))


def downgrade() -> None:
    with op.batch_alter_table("tenants") as batch:
        batch.drop_column("operating_mode")
