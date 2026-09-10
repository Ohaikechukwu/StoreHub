"""Guarantee one trusted system role for each global platform role name.

Non-system legacy roles are intentionally left in place: assigning trust from
their names would recreate the escalation this migration prevents. Runtime
checks reject them, while this partial unique index prevents duplicate trusted
identities from being introduced later.
"""

import sqlalchemy as sa

from alembic import op


revision = "0101_trusted_platform_role_identity"
down_revision = "0100_product_category_register"
branch_labels = None
depends_on = None


_PREDICATE = (
    "tenant_id IS NULL AND is_system AND is_global AND name IN "
    "('platform_super_admin', 'platform_admin', 'platform_support')"
)


def upgrade() -> None:
    op.create_index(
        "uq_roles_system_global_platform_name",
        "roles",
        ["name"],
        unique=True,
        postgresql_where=sa.text(_PREDICATE),
        sqlite_where=sa.text(_PREDICATE),
    )


def downgrade() -> None:
    op.drop_index("uq_roles_system_global_platform_name", table_name="roles")
