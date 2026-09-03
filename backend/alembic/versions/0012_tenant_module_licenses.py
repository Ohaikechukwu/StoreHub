"""Add platform-managed module licences to tenants."""

from alembic import op
import sqlalchemy as sa


revision = "0012_tenant_module_licenses"
down_revision = "0011_platform_tenant_lifecycle"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    columns = {column["name"] for column in inspector.get_columns("tenants")}
    if "licensed_modules" not in columns:
        op.add_column("tenants", sa.Column("licensed_modules", sa.JSON(), nullable=False,
                                             server_default="[]"))
    op.execute("UPDATE tenants SET licensed_modules = '[]' WHERE licensed_modules IS NULL")
    # SQLite cannot alter nullability in place. New SQLite databases receive the
    # non-null column above; this branch also accommodates a previously partial run.
    if connection.dialect.name != "sqlite":
        op.alter_column("tenants", "licensed_modules", nullable=False, server_default=None)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "licensed_modules" in {column["name"] for column in inspector.get_columns("tenants")}:
        op.drop_column("tenants", "licensed_modules")
