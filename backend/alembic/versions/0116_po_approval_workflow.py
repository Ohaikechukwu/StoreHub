"""PO approval workflow: created_by, submitted_at, approved_by stamps."""
import sqlalchemy as sa

from alembic import op

revision = "0116_po_approval_workflow"
down_revision = "0115_gift_cards"
branch_labels = None
depends_on = None


def _has_column(inspector, table: str, column: str) -> bool:
    return column in {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not _has_column(inspector, "purchase_orders", "created_by_user_id"):
        op.add_column("purchase_orders", sa.Column("created_by_user_id", sa.Uuid(),
                                                   sa.ForeignKey("users.id"), nullable=True))
    if not _has_column(inspector, "purchase_orders", "submitted_at"):
        op.add_column("purchase_orders", sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True))
    if not _has_column(inspector, "purchase_orders", "approved_by_user_id"):
        op.add_column("purchase_orders", sa.Column("approved_by_user_id", sa.Uuid(),
                                                   sa.ForeignKey("users.id"), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for column in ("approved_by_user_id", "submitted_at", "created_by_user_id"):
        if _has_column(inspector, "purchase_orders", column):
            op.drop_column("purchase_orders", column)
