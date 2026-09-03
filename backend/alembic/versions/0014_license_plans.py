"""Add platform-managed annual license plans."""

from alembic import op
from app.models.base import Base
from app.models import licensing as _licensing  # noqa: F401

revision = "0014_license_plans"
down_revision = "0013_annual_licenses"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if "license_plans" not in bind.dialect.get_table_names(bind):
        Base.metadata.tables["license_plans"].create(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if "license_plans" in bind.dialect.get_table_names(bind):
        Base.metadata.tables["license_plans"].drop(bind)
