"""Add patient communication thread identifiers."""
from alembic import op
import sqlalchemy as sa
revision = "0072_portal_threads"
down_revision = "0071_patient_portal_accounts"
branch_labels = None
depends_on = None
def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("patient_communications")}
    if "thread_id" not in columns:
        op.add_column("patient_communications", sa.Column("thread_id", sa.Uuid(), nullable=True))
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("patient_communications")}
    if "ix_patient_communications_thread_id" not in indexes:
        op.create_index("ix_patient_communications_thread_id", "patient_communications", ["thread_id"])
def downgrade() -> None:
    op.drop_index("ix_patient_communications_thread_id", table_name="patient_communications")
    op.drop_column("patient_communications", "thread_id")
