"""Add idempotent POS checkout and parked sale records."""

import sqlalchemy as sa

from alembic import op


# Alembic's default version table (and this project's existing table) stores
# revision identifiers in VARCHAR(32).  Keep this identifier within that limit
# so upgrading an already-provisioned PostgreSQL database can record the head.
revision = "0030_pos_checkout_safety"
down_revision = "0029_cash_session_closed_at"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite cannot add a table constraint in place. Batch mode uses a table
    # rebuild there and remains a normal ALTER operation on PostgreSQL.
    with op.batch_alter_table("sales") as batch:
        batch.add_column(sa.Column("client_request_id", sa.String(length=80), nullable=True))
        batch.create_unique_constraint(
            "uq_sales_tenant_client_request", ["tenant_id", "client_request_id"]
        )
    op.create_table(
        "held_sales",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("branch_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        sa.Column("cash_session_id", sa.Uuid(), nullable=True),
        sa.Column("reference", sa.String(length=80), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="held", nullable=False),
        sa.Column("note", sa.String(length=240), nullable=True),
        sa.Column("subtotal", sa.Numeric(14, 2), server_default="0", nullable=False),
        sa.Column("line_count", sa.Integer(), server_default="0", nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["branch_id"], ["branches.id"]),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["customer_id"], ["customers.id"]),
        sa.ForeignKeyConstraint(["cash_session_id"], ["cash_sessions.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("reference"),
    )
    op.create_index("ix_held_sales_tenant_id", "held_sales", ["tenant_id"])
    op.create_index("ix_held_sales_branch_id", "held_sales", ["branch_id"])
    op.create_index("ix_held_sales_created_by_user_id", "held_sales", ["created_by_user_id"])
    op.create_index("ix_held_sales_customer_id", "held_sales", ["customer_id"])
    op.create_index("ix_held_sales_cash_session_id", "held_sales", ["cash_session_id"])
    op.create_table(
        "held_sale_lines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("held_sale_id", sa.Uuid(), nullable=False),
        sa.Column("product_id", sa.Uuid(), nullable=False),
        sa.Column("quantity", sa.Numeric(14, 3), nullable=False),
        sa.Column("unit_price", sa.Numeric(14, 2), nullable=False),
        sa.ForeignKeyConstraint(["held_sale_id"], ["held_sales.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_held_sale_lines_held_sale_id", "held_sale_lines", ["held_sale_id"])


def downgrade() -> None:
    op.drop_index("ix_held_sale_lines_held_sale_id", table_name="held_sale_lines")
    op.drop_table("held_sale_lines")
    for name in ("ix_held_sales_cash_session_id", "ix_held_sales_customer_id", "ix_held_sales_created_by_user_id", "ix_held_sales_branch_id", "ix_held_sales_tenant_id"):
        op.drop_index(name, table_name="held_sales")
    op.drop_table("held_sales")
    with op.batch_alter_table("sales") as batch:
        batch.drop_constraint("uq_sales_tenant_client_request", type_="unique")
        batch.drop_column("client_request_id")
