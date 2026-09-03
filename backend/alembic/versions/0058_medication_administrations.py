"""Add inpatient medication administration records."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0058_medication_administrations"
down_revision = "0057_emergency_visits"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("medication_administrations"):
        Base.metadata.tables["medication_administrations"].create(bind)
def downgrade() -> None:
    op.drop_table("medication_administrations")
