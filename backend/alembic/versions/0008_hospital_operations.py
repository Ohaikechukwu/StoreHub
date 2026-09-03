"""Add hospital admissions, nursing, diagnostics, and clinical billing."""

from alembic import op
import sqlalchemy as sa

from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0008_hospital_operations"
down_revision = "0007_pharmacy_controls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    for name in ("wards", "beds", "admissions", "nursing_notes", "lab_orders",
                 "radiology_orders", "clinical_invoices"):
        if not inspector.has_table(name):
            Base.metadata.tables[name].create(connection)


def downgrade() -> None:
    connection = op.get_bind()
    for name in ("clinical_invoices", "radiology_orders", "lab_orders", "nursing_notes",
                 "admissions", "beds", "wards"):
        if sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].drop(connection)
