"""Link tenant POS capacity to an active pricing plan and globalise POS numbers."""

from collections import defaultdict

import sqlalchemy as sa
from alembic import op

revision = "0025_tenant_subscription_plan"
down_revision = "0024_backfill_open_cash_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tenant_columns = {column["name"] for column in inspector.get_columns("tenants")}
    with op.batch_alter_table("tenants") as batch:
        if "license_plan_id" not in tenant_columns:
            batch.add_column(sa.Column("license_plan_id", sa.Uuid(), nullable=True))
            batch.create_foreign_key("fk_tenants_license_plan", "license_plans", ["license_plan_id"], ["id"])
            batch.create_index("ix_tenants_license_plan_id", ["license_plan_id"])
        if "license_plan_expires_at" not in tenant_columns:
            batch.add_column(sa.Column("license_plan_expires_at", sa.DateTime(timezone=True), nullable=True))

    # Early cash-point provisioning was branch-scoped and may have seeded CP 1
    # for every branch. Preserve every terminal, but renumber later duplicates
    # so terminal numbers are unique throughout a tenant before adding the
    # company-wide constraint.
    rows = bind.execute(sa.text(
        "SELECT id, tenant_id, number FROM cash_points ORDER BY tenant_id, number, created_at, id"
    )).mappings().all()
    used: dict[object, set[int]] = defaultdict(set)
    next_number: dict[object, int] = defaultdict(lambda: 1)
    cash_points = sa.table("cash_points", sa.column("id", sa.Uuid()), sa.column("number", sa.Integer()))
    for row in rows:
        tenant_id, number = row["tenant_id"], int(row["number"])
        if number in used[tenant_id]:
            candidate = max(next_number[tenant_id], 1)
            while candidate in used[tenant_id]:
                candidate += 1
            op.execute(cash_points.update().where(cash_points.c.id == row["id"]).values(number=candidate))
            number = candidate
        used[tenant_id].add(number)
        next_number[tenant_id] = max(next_number[tenant_id], number + 1)

    unique_constraints = {item["name"] for item in inspector.get_unique_constraints("cash_points")}
    with op.batch_alter_table("cash_points") as batch:
        if "uq_cash_points_branch_number" in unique_constraints:
            batch.drop_constraint("uq_cash_points_branch_number", type_="unique")
        if "uq_cash_points_tenant_number" not in unique_constraints:
            batch.create_unique_constraint("uq_cash_points_tenant_number", ["tenant_id", "number"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    with op.batch_alter_table("cash_points") as batch:
        if "uq_cash_points_tenant_number" in {item["name"] for item in inspector.get_unique_constraints("cash_points")}:
            batch.drop_constraint("uq_cash_points_tenant_number", type_="unique")
        batch.create_unique_constraint("uq_cash_points_branch_number", ["tenant_id", "branch_id", "number"])
    tenant_columns = {column["name"] for column in inspector.get_columns("tenants")}
    with op.batch_alter_table("tenants") as batch:
        if "license_plan_id" in tenant_columns:
            batch.drop_index("ix_tenants_license_plan_id")
            batch.drop_constraint("fk_tenants_license_plan", type_="foreignkey")
            batch.drop_column("license_plan_id")
        if "license_plan_expires_at" in tenant_columns:
            batch.drop_column("license_plan_expires_at")
