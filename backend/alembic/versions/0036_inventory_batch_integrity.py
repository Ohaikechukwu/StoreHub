"""Persist movement-level cost and return-to-sale-line traceability."""

import sqlalchemy as sa
from alembic import op


revision = "0036_inventory_batch_integrity"
down_revision = "0035_product_manufacturer"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Stock movements are the immutable allocation ledger.  Keeping the cost
    # on every row means batch valuation survives later product-price edits.
    op.add_column("stock_movements", sa.Column("unit_cost", sa.Numeric(14, 2), nullable=True))
    op.add_column("sale_return_lines", sa.Column("source_sale_line_id", sa.UUID(), nullable=True))
    op.create_index("ix_sale_return_lines_source_sale_line_id", "sale_return_lines", ["source_sale_line_id"])
    if op.get_bind().dialect.name != "sqlite":
        op.create_foreign_key(
            "fk_sale_return_lines_source_sale_line_id", "sale_return_lines", "sale_lines",
            ["source_sale_line_id"], ["id"],
        )


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        op.drop_constraint("fk_sale_return_lines_source_sale_line_id", "sale_return_lines", type_="foreignkey")
    op.drop_index("ix_sale_return_lines_source_sale_line_id", table_name="sale_return_lines")
    op.drop_column("sale_return_lines", "source_sale_line_id")
    op.drop_column("stock_movements", "unit_cost")