"""Add optional manufacturer barcodes alongside internal stock codes."""

import sqlalchemy as sa
from alembic import op

revision = "0015_product_barcodes"
down_revision = "0014_license_plans"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("products") as batch:
        batch.add_column(sa.Column("barcode", sa.String(length=120), nullable=True))
        batch.create_unique_constraint("uq_products_tenant_barcode", ["tenant_id", "barcode"])


def downgrade() -> None:
    with op.batch_alter_table("products") as batch:
        batch.drop_constraint("uq_products_tenant_barcode", type_="unique")
        batch.drop_column("barcode")
