"""Add clinical record access audit events."""

from alembic import op
import sqlalchemy as sa

from app import models as _models  # noqa: F401
from app.models.base import Base

revision = "0009_privacy_access_events"
down_revision = "0008_hospital_operations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if not sa.inspect(connection).has_table("clinical_access_events"):
        Base.metadata.tables["clinical_access_events"].create(connection)


def downgrade() -> None:
    connection = op.get_bind()
    if sa.inspect(connection).has_table("clinical_access_events"):
        Base.metadata.tables["clinical_access_events"].drop(connection)
