"""Track communication delivery retries and failures."""
from alembic import op
import sqlalchemy as sa
revision = "0069_communication_delivery_tracking"
down_revision = "0068_radiology_report_approval"
branch_labels = None
depends_on = None
def upgrade() -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("patient_communications")}
    if "retry_count" not in columns:
        op.add_column("patient_communications", sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"))
    if "failure_reason" not in columns:
        op.add_column("patient_communications", sa.Column("failure_reason", sa.Text(), nullable=True))
def downgrade() -> None:
    op.drop_column("patient_communications", "failure_reason")
    op.drop_column("patient_communications", "retry_count")
