"""Add structured patient problem list."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0056_patient_problems"
down_revision = "0055_patient_insurance"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("patient_problems"):
        Base.metadata.tables["patient_problems"].create(bind)
def downgrade() -> None:
    op.drop_table("patient_problems")
