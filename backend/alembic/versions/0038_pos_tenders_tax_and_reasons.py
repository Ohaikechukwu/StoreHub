"""Record POS tax, discount context, and tender-specific settlement."""

import sqlalchemy as sa
from alembic import op


revision = "0038_pos_tenders_tax_and_reasons"
down_revision = "0037_product_master_and_price_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("sales") as batch:
        batch.add_column(sa.Column("discount_reason", sa.String(length=240), nullable=True))
        batch.add_column(sa.Column("tax_rate", sa.Numeric(6, 3), nullable=False, server_default="0"))
        batch.add_column(sa.Column("tax_amount", sa.Numeric(14, 2), nullable=False, server_default="0"))
    if op.get_bind().dialect.name != "sqlite":
        op.alter_column("sales", "tax_rate", server_default=None)
        op.alter_column("sales", "tax_amount", server_default=None)


def downgrade() -> None:
    with op.batch_alter_table("sales") as batch:
        batch.drop_column("tax_amount")
        batch.drop_column("tax_rate")
        batch.drop_column("discount_reason")
