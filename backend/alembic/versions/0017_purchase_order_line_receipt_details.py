"""Keep supplier invoice batch and expiry details with draft purchase order lines."""

import sqlalchemy as sa
from alembic import op

revision = "0017_po_line_receipt_details"
down_revision = "0016_po_invoice_details"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("purchase_order_lines") as batch:
        batch.add_column(sa.Column("batch_number", sa.String(length=100), nullable=True))
        batch.add_column(sa.Column("expiry_date", sa.Date(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("purchase_order_lines") as batch:
        batch.drop_column("expiry_date")
        batch.drop_column("batch_number")
