"""Add radiology scheduling and resource fields."""
from alembic import op
import sqlalchemy as sa
revision = "0061_radiology_scheduling"
down_revision = "0060_lab_quality_controls"
branch_labels = None
depends_on = None
def upgrade() -> None:
    op.add_column("radiology_orders", sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=True))
    op.add_column("radiology_orders", sa.Column("modality", sa.String(length=60), nullable=True))
    op.add_column("radiology_orders", sa.Column("room", sa.String(length=80), nullable=True))
    op.add_column("radiology_orders", sa.Column("technician_id", sa.Uuid(), nullable=True))
def downgrade() -> None:
    for name in ("technician_id", "room", "modality", "scheduled_for"):
        op.drop_column("radiology_orders", name)
