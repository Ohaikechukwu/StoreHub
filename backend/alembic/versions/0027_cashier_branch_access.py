"""Let cashier sales roles load their allowed branch selector."""

import uuid

import sqlalchemy as sa

from alembic import op

revision = "0027_cashier_branch_access"
down_revision = "0026_employee_user_management"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    permission_id = bind.execute(sa.text(
        "SELECT id FROM permissions WHERE code = 'catalog.branch.read'"
    )).scalar()
    if not permission_id:
        return
    role_rows = bind.execute(sa.text(
        "SELECT id FROM roles WHERE name IN ('cashier', 'store_cashier')"
    )).mappings().all()
    assignments = sa.table(
        "role_permissions",
        sa.column("id", sa.Uuid()),
        sa.column("role_id", sa.Uuid()),
        sa.column("permission_id", sa.Uuid()),
        sa.column("effect", sa.String()),
        sa.column("conditions", sa.JSON()),
    )
    for role in role_rows:
        exists = bind.execute(sa.select(assignments.c.id).where(
            assignments.c.role_id == role["id"], assignments.c.permission_id == permission_id,
        )).scalar()
        if not exists:
            op.execute(assignments.insert().values(
                id=uuid.uuid4(), role_id=role["id"], permission_id=permission_id,
                effect="allow", conditions={},
            ))


def downgrade() -> None:
    bind = op.get_bind()
    permission_id = bind.execute(sa.text(
        "SELECT id FROM permissions WHERE code = 'catalog.branch.read'"
    )).scalar()
    if not permission_id:
        return
    bind.execute(sa.text("""
        DELETE FROM role_permissions
        WHERE permission_id = :permission_id
          AND role_id IN (SELECT id FROM roles WHERE name IN ('cashier', 'store_cashier'))
    """), {"permission_id": permission_id})
