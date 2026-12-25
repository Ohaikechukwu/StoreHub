"""Till devices: paired till PCs for multi-till LAN stores."""
import sqlalchemy as sa

from alembic import op

revision = "0118_till_devices"
down_revision = "0117_stock_takes"
branch_labels = None
depends_on = None


def _has_table(inspector, table: str) -> bool:
    return table in inspector.get_table_names()


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _has_table(inspector, "till_devices"):
        return
    op.create_table(
        "till_devices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("branch_id", sa.Uuid(), sa.ForeignKey("branches.id"), nullable=False),
        sa.Column("device_code", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("cash_point_id", sa.Uuid(), sa.ForeignKey("cash_points.id"), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("approved_by_user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.UniqueConstraint("tenant_id", "device_code", name="uq_till_devices_tenant_code"),
        sa.UniqueConstraint("cash_point_id", name="uq_till_devices_cash_point"),
    )
    op.create_index("ix_till_devices_tenant_id", "till_devices", ["tenant_id"])
    op.create_index("ix_till_devices_branch_id", "till_devices", ["branch_id"])
    op.create_index("ix_till_devices_cash_point_id", "till_devices", ["cash_point_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _has_table(inspector, "till_devices"):
        op.drop_index("ix_till_devices_cash_point_id", table_name="till_devices")
        op.drop_index("ix_till_devices_branch_id", table_name="till_devices")
        op.drop_index("ix_till_devices_tenant_id", table_name="till_devices")
        op.drop_table("till_devices")
