"""Add tenant consultation fees, appointment clearance, and per-service HMO evidence.

No existing appointment is automatically released.  Historical appointments
must be paid, HMO-verified, or emergency-authorized through the same audited
paths as new appointments.
"""

from alembic import op
import sqlalchemy as sa


revision = "0079_consultation_and_hmo_service_coverage"
down_revision = "0078_backfill_paid_service_authorizations"
branch_labels = None
depends_on = None


def audit_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("appointments")}
    if "preferred_clinician_id" not in columns:
        op.add_column("appointments", sa.Column("preferred_clinician_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=True))
    if "consultation_invoice_id" not in columns:
        op.add_column("appointments", sa.Column("consultation_invoice_id", sa.Uuid(), sa.ForeignKey("clinical_invoices.id"), nullable=True))
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("appointments")}
    if "uq_appointments_consultation_invoice" not in indexes:
        if bind.dialect.name == "sqlite":
            op.create_index("uq_appointments_consultation_invoice", "appointments", ["consultation_invoice_id"], unique=True)
        else:
            op.create_unique_constraint("uq_appointments_consultation_invoice", "appointments", ["consultation_invoice_id"])

    op.create_table(
        "consultation_fee_policies",
        *audit_columns(),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="NGN"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("configured_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
    )
    op.create_index("ix_consultation_fee_policies_tenant_id", "consultation_fee_policies", ["tenant_id"])

    op.create_table(
        "hmo_service_coverages",
        *audit_columns(),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("service_authorization_id", sa.Uuid(), sa.ForeignKey("service_authorizations.id"), nullable=False, unique=True),
        sa.Column("provider_name", sa.String(length=160), nullable=False),
        sa.Column("hmo_member_id", sa.String(length=120), nullable=False),
        sa.Column("enrollee_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("service_covered", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("pre_auth_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("pre_auth_code", sa.String(length=120), nullable=True),
        sa.Column("patient_copay_amount", sa.Numeric(14, 2), nullable=False, server_default="0"),
        sa.Column("hmo_covered_amount", sa.Numeric(14, 2), nullable=False, server_default="0"),
        sa.Column("verification_method", sa.String(length=30), nullable=False, server_default="manual"),
        sa.Column("verified_by", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
    )
    op.create_index("ix_hmo_service_coverages_tenant_id", "hmo_service_coverages", ["tenant_id"])
    op.create_index("ix_hmo_service_coverages_service_authorization_id", "hmo_service_coverages", ["service_authorization_id"])


def downgrade() -> None:
    op.drop_index("ix_hmo_service_coverages_service_authorization_id", table_name="hmo_service_coverages")
    op.drop_index("ix_hmo_service_coverages_tenant_id", table_name="hmo_service_coverages")
    op.drop_table("hmo_service_coverages")
    op.drop_index("ix_consultation_fee_policies_tenant_id", table_name="consultation_fee_policies")
    op.drop_table("consultation_fee_policies")
    op.drop_constraint("uq_appointments_consultation_invoice", "appointments", type_="unique")
    op.drop_column("appointments", "consultation_invoice_id")
    op.drop_column("appointments", "preferred_clinician_id")
