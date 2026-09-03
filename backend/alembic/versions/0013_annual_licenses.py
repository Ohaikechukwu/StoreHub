"""Add annual system and module licence records."""

from alembic import op
from app.models.base import Base
from app.models import licensing as _licensing  # noqa: F401

revision = "0013_annual_licenses"
down_revision = "0012_tenant_module_licenses"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    for name in ("admin_system_licenses", "tenant_module_licenses", "license_payments"):
        if name not in bind.dialect.get_table_names(bind):
            Base.metadata.tables[name].create(bind)


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("license_payments", "tenant_module_licenses", "admin_system_licenses"):
        if name in bind.dialect.get_table_names(bind):
            Base.metadata.tables[name].drop(bind)
