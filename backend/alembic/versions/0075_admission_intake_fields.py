"""Add clinical and operational admission intake fields."""

from alembic import op
import sqlalchemy as sa


revision = "0075_admission_intake_fields"
down_revision = "0074_patient_enrichment_fields"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    is_sqlite = bind.dialect.name == "sqlite"
    columns = {column["name"] for column in sa.inspect(bind).get_columns("admissions")}
    additions = [
        sa.Column("admitting_clinician_id", sa.Uuid(), nullable=True) if is_sqlite else sa.Column("admitting_clinician_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("ward_id", sa.Uuid(), nullable=True) if is_sqlite else sa.Column("ward_id", sa.Uuid(), sa.ForeignKey("wards.id"), nullable=True),
        sa.Column("admission_type", sa.String(length=20), nullable=False, server_default="elective"),
        sa.Column("provisional_diagnosis", sa.Text(), nullable=True),
        sa.Column("payment_type", sa.String(length=30), nullable=True),
        sa.Column("referring_doctor", sa.String(length=160), nullable=True),
        sa.Column("expected_length_of_stay_days", sa.Integer(), nullable=True),
        sa.Column("attendant_name", sa.String(length=160), nullable=True),
        sa.Column("attendant_phone", sa.String(length=40), nullable=True),
        sa.Column("attendant_relationship", sa.String(length=80), nullable=True),
    ]
    for column in additions:
        if column.name not in columns:
            op.add_column("admissions", column)
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("admissions")}
    if "ix_admissions_admitting_clinician_id" not in indexes:
        op.create_index("ix_admissions_admitting_clinician_id", "admissions", ["admitting_clinician_id"])
    if "ix_admissions_ward_id" not in indexes:
        op.create_index("ix_admissions_ward_id", "admissions", ["ward_id"])


def downgrade() -> None:
    op.drop_index("ix_admissions_ward_id", table_name="admissions")
    op.drop_index("ix_admissions_admitting_clinician_id", table_name="admissions")
    for column in ("attendant_relationship", "attendant_phone", "attendant_name", "expected_length_of_stay_days", "referring_doctor", "payment_type", "provisional_diagnosis", "admission_type", "ward_id", "admitting_clinician_id"):
        op.drop_column("admissions", column)
