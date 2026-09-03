"""Add outpatient appointment hand-offs and diagnostic review metadata."""

import sqlalchemy as sa

from alembic import op
from app import models as _models  # noqa: F401
from app.models.base import Base


revision = "0051_appointments_and_lab_reviews"
down_revision = "0050_diagnostic_order_billing"
branch_labels = None
depends_on = None


def _columns(inspector, table: str) -> set[str]:
    return {column["name"] for column in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("appointments"):
        Base.metadata.tables["appointments"].create(bind)
    if inspector.has_table("lab_orders"):
        columns = _columns(inspector, "lab_orders")
        if "reviewed_by" not in columns:
            op.add_column("lab_orders", sa.Column("reviewed_by", sa.Uuid(), nullable=True))
        if bind.dialect.name != "sqlite" and "reviewed_by" in _columns(sa.inspect(bind), "lab_orders"):
            op.create_foreign_key("fk_lab_orders_reviewed_by", "lab_orders", "users",
                                  ["reviewed_by"], ["id"])
        if "reviewed_at" not in columns:
            op.add_column("lab_orders", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("lab_orders"):
        columns = _columns(inspector, "lab_orders")
        if "reviewed_by" in columns:
            op.drop_constraint("fk_lab_orders_reviewed_by", "lab_orders", type_="foreignkey")
            op.drop_column("lab_orders", "reviewed_by")
        if "reviewed_at" in columns:
            op.drop_column("lab_orders", "reviewed_at")
    if inspector.has_table("appointments"):
        op.drop_table("appointments")
