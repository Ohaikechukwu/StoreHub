"""Operational alerts: per-key delivery cooldowns (low stock, summaries, debtors)."""
import sqlalchemy as sa

from alembic import op

revision = "0113_alert_deliveries"
down_revision = "0112_supplier_returns"
branch_labels = None
depends_on = None


def _has_table(inspector, table: str) -> bool:
    return table in inspector.get_table_names()


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _has_table(inspector, "alert_deliveries"):
        return
    op.create_table(
        "alert_deliveries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("alert_type", sa.String(length=40), nullable=False),
        sa.Column("dedupe_key", sa.String(length=200), nullable=False),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "alert_type", "dedupe_key", name="uq_alert_deliveries_key"),
    )
    op.create_index("ix_alert_deliveries_tenant_id", "alert_deliveries", ["tenant_id"])
    op.create_index("ix_alert_deliveries_alert_type", "alert_deliveries", ["alert_type"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _has_table(inspector, "alert_deliveries"):
        op.drop_index("ix_alert_deliveries_alert_type", table_name="alert_deliveries")
        op.drop_index("ix_alert_deliveries_tenant_id", table_name="alert_deliveries")
        op.drop_table("alert_deliveries")
