"""Add patient insurance coverage records."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0055_patient_insurance"
down_revision = "0054_patient_contacts"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("patient_insurance"):
        Base.metadata.tables["patient_insurance"].create(bind)
def downgrade() -> None:
    op.drop_table("patient_insurance")
