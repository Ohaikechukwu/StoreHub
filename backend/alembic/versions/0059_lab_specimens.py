"""Add laboratory specimen accession and collection tracking."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0059_lab_specimens"
down_revision = "0058_medication_administrations"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("lab_specimens"):
        Base.metadata.tables["lab_specimens"].create(bind)
def downgrade() -> None:
    op.drop_table("lab_specimens")
