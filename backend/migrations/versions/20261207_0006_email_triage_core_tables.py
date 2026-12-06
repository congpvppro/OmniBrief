"""Create Phase 2 read-only email triage tables."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261207_0006"
down_revision: str | Sequence[str] | None = "20261205_0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "email_connections",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("gmail_address", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="disconnected",
        ),
        sa.Column("encrypted_tokens", sa.Text(), nullable=True),
        sa.Column("scopes", sa.Text(), nullable=True),
        sa.Column("last_history_id", sa.Text(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('connected', 'needs_reauth', 'disconnected')",
            name="ck_email_connections_status",
        ),
    )

    op.create_table(
        "emails",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("gmail_message_id", sa.Text(), nullable=False),
        sa.Column("thread_id", sa.Text(), nullable=False),
        sa.Column("from_name", sa.Text(), nullable=False, server_default=""),
        sa.Column("from_email", sa.Text(), nullable=False),
        sa.Column("from_domain", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False, server_default=""),
        sa.Column("snippet", sa.Text(), nullable=False, server_default=""),
        sa.Column("body_clean", sa.Text(), nullable=False, server_default=""),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("has_unsubscribe", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_reply_to_me", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("gmail_is_unread", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("synced_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "owner_id",
            "gmail_message_id",
            name="uq_emails_owner_gmail_message_id",
        ),
    )
    op.create_index(
        "ix_emails_owner_received_at",
        "emails",
        ["owner_id", sa.text("received_at DESC")],
    )
    op.create_index("ix_emails_owner_thread_id", "emails", ["owner_id", "thread_id"])
    op.create_index("ix_emails_owner_from_domain", "emails", ["owner_id", "from_domain"])

    op.create_table(
        "email_classifications",
        sa.Column(
            "email_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("emails.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column("tray", sa.String(length=32), nullable=False),
        sa.Column(
            "tray_probs_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column("topic", sa.String(length=32), nullable=False),
        sa.Column("urgency", sa.SmallInteger(), nullable=False),
        sa.Column("is_personal", sa.Float(precision=53), nullable=False),
        sa.Column("low_confidence", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_calibrated", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("classified_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "tray IN ('needs_reply', 'updates', 'promotional', 'sales', 'spam')",
            name="ck_email_classifications_tray",
        ),
        sa.CheckConstraint(
            "topic IN ('career', 'school', 'finance', 'general')",
            name="ck_email_classifications_topic",
        ),
        sa.CheckConstraint(
            "urgency >= 1 AND urgency <= 5",
            name="ck_email_classifications_urgency",
        ),
        sa.CheckConstraint(
            "is_personal >= 0.0 AND is_personal <= 1.0",
            name="ck_email_classifications_is_personal",
        ),
        sa.CheckConstraint(
            "provider IN ('jev', 'llm')",
            name="ck_email_classifications_provider",
        ),
    )

    op.create_table(
        "email_feedback",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True, nullable=False),
        sa.Column(
            "email_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("emails.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("value", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('corrected_tray', 'handled', 'unhandled')",
            name="ck_email_feedback_kind",
        ),
    )
    op.create_index(
        "ix_email_feedback_owner_email_created",
        "email_feedback",
        ["owner_id", "email_id", sa.text("created_at DESC")],
    )

    op.create_table(
        "email_sync_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trigger_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("phase", sa.String(length=32), nullable=False),
        sa.Column("fetched_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("total_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "trigger_type IN ('manual_initial', 'manual_new', 'manual_older', 'scheduled')",
            name="ck_email_sync_runs_trigger_type",
        ),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'failed')",
            name="ck_email_sync_runs_status",
        ),
        sa.CheckConstraint(
            "phase IN ('listing', 'fetching', 'done')",
            name="ck_email_sync_runs_phase",
        ),
    )
    op.create_index(
        "uq_email_sync_runs_owner_running",
        "email_sync_runs",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "ix_email_sync_runs_owner_started_at",
        "email_sync_runs",
        ["owner_id", sa.text("started_at DESC")],
    )

    op.create_table(
        "email_triage_state",
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("rate_limited", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_tick_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("run_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("run_finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("run_classified", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("run_failed", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("run_total", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("run_input_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("email_triage_state")
    op.drop_index("ix_email_sync_runs_owner_started_at", table_name="email_sync_runs")
    op.drop_index("uq_email_sync_runs_owner_running", table_name="email_sync_runs")
    op.drop_table("email_sync_runs")
    op.drop_index("ix_email_feedback_owner_email_created", table_name="email_feedback")
    op.drop_table("email_feedback")
    op.drop_table("email_classifications")
    op.drop_index("ix_emails_owner_from_domain", table_name="emails")
    op.drop_index("ix_emails_owner_thread_id", table_name="emails")
    op.drop_index("ix_emails_owner_received_at", table_name="emails")
    op.drop_table("emails")
    op.drop_table("email_connections")
