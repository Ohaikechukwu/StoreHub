"""Add direct conversations, messages, and notification links."""

import sqlalchemy as sa

from alembic import op


revision = "0093_internal_direct_messages"
down_revision = "0092_add_tenant_login_badges"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("internal_notifications") as batch:
        batch.add_column(sa.Column("link", sa.String(length=500), nullable=True))

    op.create_table(
        "internal_conversations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=30), nullable=False, server_default="staff_direct"),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("last_message_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_message_preview", sa.String(length=240), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_internal_conversations_tenant_id", "internal_conversations", ["tenant_id"])
    op.create_index("ix_internal_conversations_last_message_at", "internal_conversations", ["last_message_at"])

    op.create_table(
        "internal_conversation_participants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("patient_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["conversation_id"], ["internal_conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["patient_id"], ["patients.id"]),
        sa.CheckConstraint("user_id IS NOT NULL OR patient_id IS NOT NULL", name="ck_conversation_participant_identity"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_internal_conversation_participants_conversation_id", "internal_conversation_participants", ["conversation_id"])
    op.create_index("ix_internal_conversation_participants_user_id", "internal_conversation_participants", ["user_id"])
    op.create_index("ix_internal_conversation_participants_patient_id", "internal_conversation_participants", ["patient_id"])

    op.create_table(
        "internal_messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("sender_user_id", sa.Uuid(), nullable=True),
        sa.Column("sender_patient_id", sa.Uuid(), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["conversation_id"], ["internal_conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["sender_user_id"], ["users.id"]),
        sa.ForeignKeyConstraint(["sender_patient_id"], ["patients.id"]),
        sa.CheckConstraint("sender_user_id IS NOT NULL OR sender_patient_id IS NOT NULL", name="ck_internal_message_sender"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_internal_messages_conversation_id", "internal_messages", ["conversation_id"])
    op.create_index("ix_internal_messages_sender_user_id", "internal_messages", ["sender_user_id"])
    op.create_index("ix_internal_messages_sender_patient_id", "internal_messages", ["sender_patient_id"])


def downgrade() -> None:
    op.drop_table("internal_messages")
    op.drop_table("internal_conversation_participants")
    op.drop_table("internal_conversations")
    with op.batch_alter_table("internal_notifications") as batch:
        batch.drop_column("link")
