"""Record the supplier delivery reference alongside a PO invoice."""

import sqlalchemy as sa
from alembic import op


revision = "0039_purchase_delivery_reference"
down_revision = "0038_pos_tenders_tax_and_reasons"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("purchase_orders", sa.Column("delivery_note_number", sa.String(length=100), nullable=True))


def downgrade() -> None:
    op.drop_column("purchase_orders", "delivery_note_number")
