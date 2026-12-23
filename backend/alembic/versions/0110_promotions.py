"""Promotions: automatic best-wins checkout discounts.

Creates the promotion register and stamps sale lines (and their sale header)
with the discount the engine granted, keeping it separate from the cashier's
manual discount so reports can distinguish negotiated from configured.
"""
import sqlalchemy as sa

from alembic import op

revision = "0110_promotions"
down_revision = "0109_remove_health_modules"
branch_labels = None
depends_on = None


def _has_table(inspector, table: str) -> bool:
    return table in inspector.get_table_names()


def _has_column(inspector, table: str, column: str) -> bool:
    return column in {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not _has_table(inspector, "promotions"):
        op.create_table(
            "promotions",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("branch_id", sa.Uuid(), sa.ForeignKey("branches.id"), nullable=True),
            sa.Column("name", sa.String(length=160), nullable=False),
            sa.Column("kind", sa.String(length=20), nullable=False),
            sa.Column("value", sa.Numeric(10, 4), nullable=False),
            sa.Column("scope_type", sa.String(length=20), nullable=False),
            sa.Column("scope_values", sa.JSON(), nullable=False),
            sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        )
        op.create_index("ix_promotions_tenant_active", "promotions", ["tenant_id", "active"])
        op.create_index("ix_promotions_tenant_window", "promotions", ["tenant_id", "starts_at", "ends_at"])
        op.create_index("ix_promotions_branch_id", "promotions", ["branch_id"])

    if not _has_column(inspector, "sales", "promotion_discount"):
        op.add_column("sales", sa.Column("promotion_discount", sa.Numeric(14, 2),
                                         nullable=False, server_default="0"))
    if not _has_column(inspector, "sale_lines", "promotion_id"):
        op.add_column("sale_lines", sa.Column("promotion_id", sa.Uuid(),
                                              sa.ForeignKey("promotions.id"), nullable=True))
        op.create_index("ix_sale_lines_promotion_id", "sale_lines", ["promotion_id"])
    if not _has_column(inspector, "sale_lines", "line_discount"):
        op.add_column("sale_lines", sa.Column("line_discount", sa.Numeric(14, 2),
                                              nullable=False, server_default="0"))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _has_column(inspector, "sale_lines", "line_discount"):
        op.drop_column("sale_lines", "line_discount")
    if _has_column(inspector, "sale_lines", "promotion_id"):
        op.drop_index("ix_sale_lines_promotion_id", table_name="sale_lines")
        op.drop_column("sale_lines", "promotion_id")
    if _has_column(inspector, "sales", "promotion_discount"):
        op.drop_column("sales", "promotion_discount")
    if _has_table(inspector, "promotions"):
        op.drop_index("ix_promotions_branch_id", table_name="promotions")
        op.drop_index("ix_promotions_tenant_window", table_name="promotions")
        op.drop_index("ix_promotions_tenant_active", table_name="promotions")
        op.drop_table("promotions")
