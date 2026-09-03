"""Add theatre booking and operation tracking."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0062_theatre_bookings"
down_revision = "0061_radiology_scheduling"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("theatre_bookings"):
        Base.metadata.tables["theatre_bookings"].create(bind)
def downgrade() -> None:
    op.drop_table("theatre_bookings")
