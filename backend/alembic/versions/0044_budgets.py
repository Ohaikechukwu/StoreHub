"""Add budgets and departmental budget lines."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0044_budgets"
down_revision = "0043_bank_reconciliation"
branch_labels = None
depends_on = None

def upgrade():
    bind = op.get_bind()
    for name in ("budgets", "budget_lines"):
        if not sa.inspect(bind).has_table(name):
            Base.metadata.tables[name].create(bind)

def downgrade():
    op.drop_table("budget_lines")
    op.drop_table("budgets")
