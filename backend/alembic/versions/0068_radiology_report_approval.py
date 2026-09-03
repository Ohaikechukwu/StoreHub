"""Add radiology report approval tracking."""
from alembic import op
import sqlalchemy as sa
revision = "0068_radiology_report_approval"
down_revision = "0067_treatment_plans"
branch_labels = None
depends_on = None
def upgrade() -> None:
    op.add_column("radiology_orders", sa.Column("approved_by", sa.Uuid(), nullable=True))
    op.add_column("radiology_orders", sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
def downgrade() -> None:
    op.drop_column("radiology_orders", "approved_at"); op.drop_column("radiology_orders", "approved_by")
