"""Reserve Cash Point 1 for tills that were already open before cash points existed."""

import sqlalchemy as sa

from alembic import op

revision = "0024_backfill_open_cash_sessions"
down_revision = "0023_cash_points"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Keep pre-existing open tills from making the seeded point look available."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("cash_points") or "cash_point_id" not in {
        column["name"] for column in inspector.get_columns("cash_sessions")
    }:
        return
    rows = bind.execute(sa.text("""
        SELECT session.id AS session_id, point.id AS cash_point_id
        FROM cash_sessions AS session
        JOIN cash_points AS point
          ON point.tenant_id = session.tenant_id
         AND point.branch_id = session.branch_id
         AND point.number = 1
        WHERE session.status = 'open' AND session.cash_point_id IS NULL
    """)).mappings().all()
    sessions = sa.table(
        "cash_sessions",
        sa.column("id", sa.Uuid()),
        sa.column("cash_point_id", sa.Uuid()),
    )
    for row in rows:
        op.execute(sessions.update().where(sessions.c.id == row["session_id"]).values(
            cash_point_id=row["cash_point_id"]))


def downgrade() -> None:
    # Do not remove a point assignment: by downgrade time it may represent a
    # legitimately opened new session, and accounting history must be preserved.
    pass
