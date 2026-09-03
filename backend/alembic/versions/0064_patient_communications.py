"""Add patient communication and reminder log."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0064_patient_communications"
down_revision = "0063_maternity_records"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("patient_communications"):
        Base.metadata.tables["patient_communications"].create(bind)
def downgrade() -> None:
    op.drop_table("patient_communications")
