"""Add tenant-user permission overrides with optional expiry."""

import uuid

import sqlalchemy as sa

from alembic import op


revision = "0028_user_permissions"
down_revision = "0027_cashier_branch_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "membership_permissions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("membership_id", sa.Uuid(), nullable=False),
        sa.Column("permission_id", sa.Uuid(), nullable=False),
        sa.Column("effect", sa.String(length=10), server_default="allow", nullable=False),
        sa.Column("conditions", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("granted_by_user_id", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(["membership_id"], ["tenant_memberships.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["permission_id"], ["permissions.id"]),
        sa.ForeignKeyConstraint(["granted_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("membership_id", "permission_id"),
    )
    op.create_index("ix_membership_permissions_membership_id", "membership_permissions", ["membership_id"])
    op.create_index("ix_membership_permissions_permission_id", "membership_permissions", ["permission_id"])
    op.create_index("ix_membership_permissions_granted_by_user_id", "membership_permissions", ["granted_by_user_id"])

    bind = op.get_bind()
    permission_id = bind.execute(
        sa.text("SELECT id FROM permissions WHERE code = 'roles.manage'")
    ).scalar()
    if permission_id:
        roles = sa.table("roles", sa.column("id", sa.Uuid()), sa.column("name", sa.String()))
        assignments = sa.table(
            "role_permissions",
            sa.column("id", sa.Uuid()),
            sa.column("role_id", sa.Uuid()),
            sa.column("permission_id", sa.Uuid()),
            sa.column("effect", sa.String()),
            sa.column("conditions", sa.JSON()),
        )
        for role_id in bind.execute(sa.select(roles.c.id).where(roles.c.name == "admin")).scalars():
            exists = bind.execute(
                sa.select(assignments.c.id).where(
                    assignments.c.role_id == role_id,
                    assignments.c.permission_id == permission_id,
                )
            ).scalar()
            if not exists:
                op.execute(assignments.insert().values(
                    id=uuid.uuid4(), role_id=role_id, permission_id=permission_id,
                    effect="allow", conditions={},
                ))


def downgrade() -> None:
    op.drop_index("ix_membership_permissions_granted_by_user_id", table_name="membership_permissions")
    op.drop_index("ix_membership_permissions_permission_id", table_name="membership_permissions")
    op.drop_index("ix_membership_permissions_membership_id", table_name="membership_permissions")
    op.drop_table("membership_permissions")
