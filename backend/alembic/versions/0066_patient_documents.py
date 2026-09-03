"""Add patient document metadata and links."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0066_patient_documents"
down_revision = "0065_insurance_eligibility"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("patient_documents"):
        Base.metadata.tables["patient_documents"].create(bind)
def downgrade() -> None:
    op.drop_table("patient_documents")
