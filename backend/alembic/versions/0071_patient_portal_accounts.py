"""Link login accounts to patient portal records."""
from alembic import op
import sqlalchemy as sa
revision = "0071_patient_portal_accounts"
down_revision = "0070_internal_notifications"
branch_labels = None
depends_on = None
def upgrade() -> None:
    op.add_column("users", sa.Column("patient_id", sa.Uuid(), nullable=True))
    if op.get_bind().dialect.name != "sqlite":
        op.create_foreign_key("fk_users_patient_id", "users", "patients", ["patient_id"], ["id"])
    op.create_index("ix_users_patient_id", "users", ["patient_id"])
def downgrade() -> None:
    op.drop_index("ix_users_patient_id", table_name="users")
    op.drop_constraint("fk_users_patient_id", "users", type_="foreignkey")
    op.drop_column("users", "patient_id")
