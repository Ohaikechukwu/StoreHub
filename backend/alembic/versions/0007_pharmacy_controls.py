"""Add pharmacy batch, controlled-drug, and insurance traceability tables."""

from alembic import op
import sqlalchemy as sa

from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0007_pharmacy_controls"
down_revision = "0006_accounting_completion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    for name in ("controlled_drug_logs", "insurance_claims"):
        if not inspector.has_table(name):
            Base.metadata.tables[name].create(connection)
    if "batch_number" not in {item["name"] for item in inspector.get_columns("dispense_lines")}:
        op.add_column("dispense_lines", sa.Column("batch_number", sa.String(80), nullable=True))


def downgrade() -> None:
    connection = op.get_bind()
    if "batch_number" in {item["name"] for item in sa.inspect(connection).get_columns("dispense_lines")}:
        op.drop_column("dispense_lines", "batch_number")
    for name in ("insurance_claims", "controlled_drug_logs"):
        if sa.inspect(connection).has_table(name):
            Base.metadata.tables[name].drop(connection)
