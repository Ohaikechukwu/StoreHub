"""Add pharmacy billing invoices."""

from alembic import op
import sqlalchemy as sa

from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0010_pharmacy_billing"
down_revision = "0009_privacy_access_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if not sa.inspect(connection).has_table("pharmacy_invoices"):
        Base.metadata.tables["pharmacy_invoices"].create(connection)


def downgrade() -> None:
    connection = op.get_bind()
    if sa.inspect(connection).has_table("pharmacy_invoices"):
        Base.metadata.tables["pharmacy_invoices"].drop(connection)
