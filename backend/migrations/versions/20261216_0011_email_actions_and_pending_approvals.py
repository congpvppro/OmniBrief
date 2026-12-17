"""Create Phase 4 `email_action_audit_logs` and `pending_approvals` tables."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261216_0011"
down_revision: str | Sequence[str] | None = "20261215_0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "email_action_audit_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action_type", sa.String(length=32), nullable=False),
        sa.Column("target_email_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("gmail_message_id", sa.Text(), nullable=True),
        sa.Column("gmail_draft_id", sa.Text(), nullable=True),
        sa.Column("thread_id", sa.Text(), nullable=True),
        sa.Column("approval_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column(
            "safe_summary_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("trace_id", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action_type IN ('draft_create', 'draft_update', 'label_or_archive', "
            "'send_email', 'trash_email')",
            name="ck_email_action_audit_action_type",
        ),
        sa.CheckConstraint(
            "status IN ('succeeded', 'failed', 'reconciled', 'rejected', 'conflict')",
            name="ck_email_action_audit_status",
        ),
    )
    op.create_index(
        "ix_email_action_audit_owner_created",
        "email_action_audit_logs",
        ["owner_id", sa.desc("created_at")],
    )

    op.create_table(
        "pending_approvals",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("chat_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("run_id", sa.Text(), nullable=False),
        sa.Column("thread_id", sa.Text(), nullable=False),
        sa.Column("tool_name", sa.String(length=64), nullable=False),
        sa.Column("args_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("args_hash", sa.String(length=64), nullable=False),
        sa.Column("preview_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("target_version", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("execution_result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "owner_id",
            "idempotency_key",
            name="uq_pending_approvals_owner_idempotency",
        ),
        sa.CheckConstraint(
            "tool_name IN ('send_email', 'delete_email')",
            name="ck_pending_approvals_tool_name",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'expired', 'executed', 'failed')",
            name="ck_pending_approvals_status",
        ),
    )
    op.create_index(
        "ix_pending_approvals_owner_status_created",
        "pending_approvals",
        ["owner_id", "status", sa.desc("created_at")],
    )
    op.create_index(
        "ix_pending_approvals_session_created",
        "pending_approvals",
        ["owner_id", "session_id", sa.desc("created_at")],
    )


def downgrade() -> None:
    op.drop_index("ix_pending_approvals_session_created", table_name="pending_approvals")
    op.drop_index("ix_pending_approvals_owner_status_created", table_name="pending_approvals")
    op.drop_table("pending_approvals")
    op.drop_index("ix_email_action_audit_owner_created", table_name="email_action_audit_logs")
    op.drop_table("email_action_audit_logs")
