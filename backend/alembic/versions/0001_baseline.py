"""Create the initial application schema."""

from alembic import op

from app.models.base import Base
from app import models as _models  # noqa: F401

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # This is a bootstrap baseline. Future revisions must use explicit Alembic
    # operations or autogenerate; production startup never calls create_all.
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind())
