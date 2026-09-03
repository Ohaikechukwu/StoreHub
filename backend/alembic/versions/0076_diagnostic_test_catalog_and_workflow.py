"""Add diagnostic test catalog and laboratory workflow fields."""

from alembic import op
import sqlalchemy as sa


revision = "0076_diagnostic_test_catalog_and_workflow"
down_revision = "0075_admission_intake_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    is_sqlite = op.get_bind().dialect.name == "sqlite"
    op.create_table(
        "diagnostic_tests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("code", sa.String(length=60), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("department", sa.String(length=20), nullable=False, server_default="laboratory"),
        sa.Column("specimen_type", sa.String(length=80), nullable=True),
        sa.Column("standard_price", sa.Numeric(14, 2), nullable=False, server_default="0"),
        sa.Column("turnaround_hours", sa.Integer(), nullable=True),
        sa.Column("result_template", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.UniqueConstraint("tenant_id", "code"),
    )
    op.create_index("ix_diagnostic_tests_tenant_id", "diagnostic_tests", ["tenant_id"])
    op.add_column("lab_orders", sa.Column("test_catalog_id", sa.Uuid(), nullable=True) if is_sqlite else sa.Column("test_catalog_id", sa.Uuid(), sa.ForeignKey("diagnostic_tests.id"), nullable=True))
    op.add_column("lab_orders", sa.Column("test_code", sa.String(length=60), nullable=True))
    op.add_column("lab_orders", sa.Column("specimen_type", sa.String(length=80), nullable=True))
    op.add_column("lab_orders", sa.Column("provisional_diagnosis", sa.Text(), nullable=True))
    op.add_column("lab_orders", sa.Column("validated_by", sa.Uuid(), nullable=True) if is_sqlite else sa.Column("validated_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True))
    op.add_column("lab_orders", sa.Column("validated_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_lab_orders_test_catalog_id", "lab_orders", ["test_catalog_id"])


def downgrade() -> None:
    op.drop_index("ix_lab_orders_test_catalog_id", table_name="lab_orders")
    for column in ("validated_at", "validated_by", "provisional_diagnosis", "specimen_type", "test_code", "test_catalog_id"):
        op.drop_column("lab_orders", column)
    op.drop_index("ix_diagnostic_tests_tenant_id", table_name="diagnostic_tests")
    op.drop_table("diagnostic_tests")
