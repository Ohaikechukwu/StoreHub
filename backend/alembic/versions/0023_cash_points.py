"""Add licensed branch cash points for staffed POS terminals."""

import uuid

import sqlalchemy as sa
from alembic import op

revision = "0023_cash_points"
down_revision = "0022_return_writeoffs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tenant_columns = {column["name"] for column in inspector.get_columns("tenants")}
    if "cash_point_limit" not in tenant_columns:
        op.add_column("tenants", sa.Column("cash_point_limit", sa.Integer(), nullable=False,
                                            server_default="1"))
    plan_columns = {column["name"] for column in inspector.get_columns("license_plans")}
    if "cash_point_limit" not in plan_columns:
        op.add_column("license_plans", sa.Column("cash_point_limit", sa.Integer(), nullable=False,
                                                  server_default="1"))
    if not inspector.has_table("cash_points"):
        cash_points = op.create_table(
            "cash_points",
            sa.Column("id", sa.Uuid(), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("branch_id", sa.Uuid(), sa.ForeignKey("branches.id"), nullable=False),
            sa.Column("number", sa.Integer(), nullable=False),
            sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.UniqueConstraint("tenant_id", "branch_id", "number", name="uq_cash_points_branch_number"),
        )
        op.create_index("ix_cash_points_tenant_id", "cash_points", ["tenant_id"])
        op.create_index("ix_cash_points_branch_id", "cash_points", ["branch_id"])
        branches = bind.execute(sa.text("SELECT id, tenant_id FROM branches")).mappings().all()
        if branches:
            op.bulk_insert(cash_points, [
                {"id": uuid.uuid4(), "tenant_id": row["tenant_id"], "branch_id": row["id"], "number": 1,
                 "active": True}
                for row in branches
            ])
            tenant_counts: dict[object, int] = {}
            for row in branches:
                tenant_counts[row["tenant_id"]] = tenant_counts.get(row["tenant_id"], 0) + 1
            tenants = sa.table("tenants", sa.column("id", sa.Uuid()), sa.column("cash_point_limit", sa.Integer()))
            for tenant_id, count in tenant_counts.items():
                op.execute(tenants.update().where(tenants.c.id == tenant_id).values(cash_point_limit=count))
    session_columns = {column["name"] for column in inspector.get_columns("cash_sessions")}
    if "cash_point_id" not in session_columns:
        with op.batch_alter_table("cash_sessions") as batch:
            batch.add_column(sa.Column("cash_point_id", sa.Uuid(), nullable=True))
            batch.create_foreign_key("fk_cash_sessions_cash_point", "cash_points", ["cash_point_id"], ["id"])
            batch.create_index("ix_cash_sessions_cash_point_id", ["cash_point_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "cash_point_id" in {column["name"] for column in inspector.get_columns("cash_sessions")}:
        with op.batch_alter_table("cash_sessions") as batch:
            batch.drop_index("ix_cash_sessions_cash_point_id")
            batch.drop_constraint("fk_cash_sessions_cash_point", type_="foreignkey")
            batch.drop_column("cash_point_id")
    if inspector.has_table("cash_points"):
        op.drop_table("cash_points")
    if "cash_point_limit" in {column["name"] for column in inspector.get_columns("license_plans")}:
        op.drop_column("license_plans", "cash_point_limit")
    if "cash_point_limit" in {column["name"] for column in inspector.get_columns("tenants")}:
        op.drop_column("tenants", "cash_point_limit")
