"""Keep draft PO price rules pending until the receipt is posted."""

import sqlalchemy as sa
from alembic import op

revision = "0020_po_line_pricing"
down_revision = "0019_product_markup_pricing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("purchase_order_lines") as batch:
        batch.add_column(sa.Column("selling_price", sa.Numeric(precision=14, scale=2), nullable=True))
        batch.add_column(sa.Column("pricing_method", sa.String(length=20), nullable=True))
        batch.add_column(sa.Column("markup_value", sa.Numeric(precision=10, scale=4), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("purchase_order_lines") as batch:
        batch.drop_column("markup_value")
        batch.drop_column("pricing_method")
        batch.drop_column("selling_price")
