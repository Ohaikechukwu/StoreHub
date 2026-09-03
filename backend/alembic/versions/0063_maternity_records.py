"""Add maternity and newborn records."""
from alembic import op
import sqlalchemy as sa
from app import models as _models  # noqa: F401
from app.models.base import Base
revision = "0063_maternity_records"
down_revision = "0062_theatre_bookings"
branch_labels = None
depends_on = None
def upgrade() -> None:
    bind = op.get_bind()
    for name in ("maternity_records", "newborn_records"):
        if not sa.inspect(bind).has_table(name): Base.metadata.tables[name].create(bind)
def downgrade() -> None:
    op.drop_table("newborn_records"); op.drop_table("maternity_records")
