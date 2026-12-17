"""SQLAlchemy 2.x persistence models owned strictly by the `email` module."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    desc,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base


class EmailConnectionModel(Base):
    """Single read-only Gmail OAuth connection per Owner (`ADR-0003`)."""

    __tablename__ = "email_connections"
    __table_args__ = (
        CheckConstraint(
            "status IN ('connected', 'needs_reauth', 'disconnected')",
            name="ck_email_connections_status",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False, unique=True)
    gmail_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="disconnected")
    encrypted_tokens: Mapped[str | None] = mapped_column(Text, nullable=True)
    scopes: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_history_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EmailModel(Base):
    """Synced Gmail inbox message scoped by Owner with sanitized plain-text body."""

    __tablename__ = "emails"
    __table_args__ = (
        UniqueConstraint("owner_id", "gmail_message_id", name="uq_emails_owner_gmail_message_id"),
        Index("ix_emails_owner_received_at", "owner_id", desc("received_at")),
        Index("ix_emails_owner_thread_id", "owner_id", "thread_id"),
        Index("ix_emails_owner_from_domain", "owner_id", "from_domain"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    gmail_message_id: Mapped[str] = mapped_column(Text, nullable=False)
    thread_id: Mapped[str] = mapped_column(Text, nullable=False)
    from_name: Mapped[str] = mapped_column(Text, nullable=False, default="")
    from_email: Mapped[str] = mapped_column(Text, nullable=False)
    from_domain: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False, default="")
    snippet: Mapped[str] = mapped_column(Text, nullable=False, default="")
    body_clean: Mapped[str] = mapped_column(Text, nullable=False, default="")
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    has_unsubscribe: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_reply_to_me: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    gmail_is_unread: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_read: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    synced_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EmailClassificationModel(Base):
    """Automated 4-dimension Triage prediction for an Email (`ADR-0004`)."""

    __tablename__ = "email_classifications"
    __table_args__ = (
        CheckConstraint(
            "tray IN ('needs_reply', 'updates', 'promotional', 'sales', 'spam')",
            name="ck_email_classifications_tray",
        ),
        CheckConstraint(
            "topic IN ('career', 'school', 'finance', 'general')",
            name="ck_email_classifications_topic",
        ),
        CheckConstraint(
            "urgency >= 1 AND urgency <= 5",
            name="ck_email_classifications_urgency",
        ),
        CheckConstraint(
            "is_personal >= 0.0 AND is_personal <= 1.0",
            name="ck_email_classifications_is_personal",
        ),
        CheckConstraint(
            "provider IN ('jev', 'llm')",
            name="ck_email_classifications_provider",
        ),
    )

    email_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("emails.id", ondelete="CASCADE"),
        primary_key=True,
    )
    tray: Mapped[str] = mapped_column(String(32), nullable=False)
    tray_probs_json: Mapped[dict[str, float]] = mapped_column(JSONB, nullable=False)
    topic: Mapped[str] = mapped_column(String(32), nullable=False)
    urgency: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    is_personal: Mapped[float] = mapped_column(Float(precision=53), nullable=False)
    low_confidence: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_calibrated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    classified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EmailFeedbackModel(Base):
    """Append-only Owner Correction and Handled event log."""

    __tablename__ = "email_feedback"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('corrected_tray', 'handled', 'unhandled')",
            name="ck_email_feedback_kind",
        ),
        Index(
            "ix_email_feedback_owner_email_created",
            "owner_id",
            "email_id",
            desc("created_at"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    email_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("emails.id", ondelete="CASCADE"),
        nullable=False,
    )
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    value: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EmailSyncRunModel(Base):
    """Durable Gmail sync run history with partial unique lock per Owner."""

    __tablename__ = "email_sync_runs"
    __table_args__ = (
        CheckConstraint(
            "trigger_type IN ('manual_initial', 'manual_new', 'manual_older', 'scheduled')",
            name="ck_email_sync_runs_trigger_type",
        ),
        CheckConstraint(
            "status IN ('running', 'completed', 'failed')",
            name="ck_email_sync_runs_status",
        ),
        CheckConstraint(
            "phase IN ('listing', 'fetching', 'done')",
            name="ck_email_sync_runs_phase",
        ),
        Index(
            "uq_email_sync_runs_owner_running",
            "owner_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
        Index("ix_email_sync_runs_owner_started_at", "owner_id", desc("started_at")),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    trigger_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    phase: Mapped[str] = mapped_column(String(32), nullable=False)
    fetched_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)


class EmailTriageStateModel(Base):
    """Durable background Triage drainer state scoped by Owner (`DEP-01`)."""

    __tablename__ = "email_triage_state"

    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rate_limited: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_tick_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    run_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    run_finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    run_classified: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    run_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    run_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    run_input_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EmailActionAuditLogModel(Base):
    """Audit log for Gmail Wave 2 write actions (draft, label/archive, send, trash)."""

    __tablename__ = "email_action_audit_logs"
    __table_args__ = (
        CheckConstraint(
            "action_type IN ('draft_create', 'draft_update', 'label_or_archive', "
            "'send_email', 'trash_email')",
            name="ck_email_action_audit_action_type",
        ),
        CheckConstraint(
            "status IN ('succeeded', 'failed', 'reconciled', 'rejected', 'conflict')",
            name="ck_email_action_audit_status",
        ),
        Index(
            "ix_email_action_audit_owner_created",
            "owner_id",
            desc("created_at"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    action_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_email_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    gmail_message_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    gmail_draft_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    thread_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    approval_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    safe_summary_json: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    trace_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
