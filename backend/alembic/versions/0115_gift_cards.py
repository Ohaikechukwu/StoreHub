"""Gift cards / store credit: prepaid tender with liability accounting."""
import sqlalchemy as sa

from alembic import op

revision = "0115_gift_cards"
down_revision = "0114_quotes"
branch_labels = None
depends_on = None


def _has_table(inspector, table: str) -> bool:
    return table in inspector.get_table_names()


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _has_table(inspector, "gift_cards"):
        return
    op.create_table(
        "gift_cards",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("code", sa.String(length=60), nullable=False),
        sa.Column("initial_amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("balance", sa.Numeric(14, 2), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("customers.id"), nullable=True),
        sa.Column("issued_note", sa.String(length=240), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "code", name="uq_gift_cards_tenant_code"),
    )
    op.create_index("ix_gift_cards_tenant_id", "gift_cards", ["tenant_id"])
    op.create_index("ix_gift_cards_customer_id", "gift_cards", ["customer_id"])
    op.create_table(
        "gift_card_transactions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("gift_card_id", sa.Uuid(), sa.ForeignKey("gift_cards.id"), nullable=False),
        sa.Column("transaction_type", sa.String(length=20), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("balance_after", sa.Numeric(14, 2), nullable=False),
        sa.Column("sale_id", sa.Uuid(), sa.ForeignKey("sales.id"), nullable=True),
        sa.Column("note", sa.String(length=240), nullable=True),
    )
    op.create_index("ix_gift_card_transactions_tenant_id", "gift_card_transactions", ["tenant_id"])
    op.create_index("ix_gift_card_transactions_gift_card_id", "gift_card_transactions", ["gift_card_id"])
    op.create_index("ix_gift_card_transactions_sale_id", "gift_card_transactions", ["sale_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _has_table(inspector, "gift_card_transactions"):
        for index in ("ix_gift_card_transactions_sale_id", "ix_gift_card_transactions_gift_card_id",
                      "ix_gift_card_transactions_tenant_id"):
            op.drop_index(index, table_name="gift_card_transactions")
        op.drop_table("gift_card_transactions")
    if _has_table(inspector, "gift_cards"):
        op.drop_index("ix_gift_cards_customer_id", table_name="gift_cards")
        op.drop_index("ix_gift_cards_tenant_id", table_name="gift_cards")
        op.drop_table("gift_cards")
