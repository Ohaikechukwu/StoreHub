"""Store supplier invoice reconciliation details on purchase orders."""

import sqlalchemy as sa
from alembic import op

revision = "0016_po_invoice_details"
down_revision = "0015_product_barcodes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("purchase_orders") as batch:
        batch.add_column(sa.Column("supplier_invoice_number", sa.String(length=100), nullable=True))
        batch.add_column(sa.Column("supplier_invoice_total", sa.Numeric(precision=14, scale=2), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("purchase_orders") as batch:
        batch.drop_column("supplier_invoice_total")
        batch.drop_column("supplier_invoice_number")
