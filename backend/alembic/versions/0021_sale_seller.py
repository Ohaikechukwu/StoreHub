"""Record the authenticated seller on each point-of-sale sale."""

import sqlalchemy as sa
from alembic import op

revision = "0021_sale_seller"
down_revision = "0020_po_line_pricing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("sales") as batch:
        batch.add_column(sa.Column("sold_by_user_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key("fk_sales_sold_by_user", "users", ["sold_by_user_id"], ["id"])
        batch.create_index("ix_sales_sold_by_user_id", ["sold_by_user_id"])

    # POS audit events historically used the authenticated user ID as their
    # device ID. Preserve that seller information for already-posted receipts.
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("""
            UPDATE sales AS sale
            SET sold_by_user_id = app_user.id
            FROM audit_events AS audit_event
            JOIN users AS app_user ON app_user.id::text = audit_event.device_id
            WHERE sale.id::text = audit_event.entity_id
              AND sale.tenant_id = audit_event.tenant_id
              AND audit_event.action = 'sale.posted'
              AND sale.sold_by_user_id IS NULL
        """)
    else:
        # SQLite stores UUIDs as 32-character values while audit payloads use
        # their hyphenated string representation. Normalise both forms before
        # matching so the historical seller backfill remains lossless locally.
        op.execute("""
            UPDATE sales AS sale
            SET sold_by_user_id = (
                SELECT app_user.id
                FROM audit_events AS audit_event
                JOIN users AS app_user
                  ON lower(replace(audit_event.device_id, '-', '')) = lower(app_user.id)
                WHERE lower(replace(audit_event.entity_id, '-', '')) = lower(sale.id)
                  AND sale.tenant_id = audit_event.tenant_id
                  AND audit_event.action = 'sale.posted'
                LIMIT 1
            )
            WHERE sale.sold_by_user_id IS NULL
              AND EXISTS (
                SELECT 1
                FROM audit_events AS audit_event
                JOIN users AS app_user
                  ON lower(replace(audit_event.device_id, '-', '')) = lower(app_user.id)
                WHERE lower(replace(audit_event.entity_id, '-', '')) = lower(sale.id)
                  AND sale.tenant_id = audit_event.tenant_id
                  AND audit_event.action = 'sale.posted'
              )
        """)


def downgrade() -> None:
    with op.batch_alter_table("sales") as batch:
        batch.drop_index("ix_sales_sold_by_user_id")
        batch.drop_constraint("fk_sales_sold_by_user", type_="foreignkey")
        batch.drop_column("sold_by_user_id")
