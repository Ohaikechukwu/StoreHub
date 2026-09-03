"""Add structured treatment plans."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0067_treatment_plans"
down_revision = "0066_patient_documents"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("treatment_plans"):
        Base.metadata.tables["treatment_plans"].create(bind)
def downgrade() -> None:
    op.drop_table("treatment_plans")
