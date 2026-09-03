"""Add bank statement reconciliation records."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0043_bank_reconciliation"
down_revision = "0042_product_service_area"
branch_labels = None
depends_on = None

def upgrade():
    bind = op.get_bind()
    for name in ("bank_statements", "bank_statement_lines"):
        if not sa.inspect(bind).has_table(name):
            Base.metadata.tables[name].create(bind)

def downgrade():
    op.drop_table("bank_statement_lines")
    op.drop_table("bank_statements")
