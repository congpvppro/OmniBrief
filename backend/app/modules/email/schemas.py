"""Pydantic HTTP request and response DTOs for the `email` module."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.modules.email.domain import (
    ConnectionStatus,
    EmailSyncMode,
    EmailSyncPhase,
    EmailSyncStatus,
    EmailSyncTriggerType,
    TopicName,
    TrayName,
)
from app.modules.email.ports import EmailSummaryRecord, EmailSyncRunRecord
from app.modules.email.service import EmailConnectionView


class EmailConnectionResponse(BaseModel):
    """Public Gmail connection status response omitting all OAuth token material."""

    status: ConnectionStatus
    gmail_address: str | None
    scopes: list[str]
    last_synced_at: datetime | None
    last_error: str | None
    oauth_configured: bool

    @classmethod
    def from_view(cls, view: EmailConnectionView) -> EmailConnectionResponse:
        return cls(
            status=view.status,
            gmail_address=view.gmail_address,
            scopes=list(view.scopes),
            last_synced_at=view.last_synced_at,
            last_error=view.last_error,
            oauth_configured=view.oauth_configured,
        )


class OAuthStartResponse(BaseModel):
    """Google OAuth consent redirect URL returned by `/api/v1/email/oauth/start`."""

    authorize_url: str


class DisconnectGmailRequest(BaseModel):
    """Disconnect payload keeping local data by default unless `purge_data=true`."""

    purge_data: bool = False


class EmailSyncTriggerRequest(BaseModel):
    """Request payload for triggering `initial`, `new`, or `older` Gmail sync."""

    mode: EmailSyncMode = "initial"
    background: bool = False


class EmailSyncRunResponse(BaseModel):
    """Serialized Gmail sync run status and progress."""

    id: UUID
    trigger_type: EmailSyncTriggerType
    status: EmailSyncStatus
    phase: EmailSyncPhase
    fetched_count: int
    total_count: int
    started_at: datetime
    finished_at: datetime | None
    error_summary: str | None

    @classmethod
    def from_record(cls, record: EmailSyncRunRecord) -> EmailSyncRunResponse:
        return cls(
            id=record.id,
            trigger_type=record.trigger_type,
            status=record.status,
            phase=record.phase,
            fetched_count=record.fetched_count,
            total_count=record.total_count,
            started_at=record.started_at,
            finished_at=record.finished_at,
            error_summary=record.error_summary,
        )


class EmailSyncRunEnvelope(BaseModel):
    """Response envelope for `POST /api/v1/email/sync`."""

    run: EmailSyncRunResponse
    already_running: bool = False


class LatestEmailSyncRunEnvelope(BaseModel):
    """Response envelope for `GET /api/v1/email/sync/latest`."""

    run: EmailSyncRunResponse | None


class EmailItemResponse(BaseModel):
    """Email list row payload omitting full plain-text body."""

    id: UUID
    gmail_message_id: str
    thread_id: str
    from_name: str
    from_email: str
    from_domain: str
    subject: str
    snippet: str
    received_at: datetime
    has_unsubscribe: bool
    is_reply_to_me: bool
    gmail_is_unread: bool
    is_read: bool
    tray: TrayName | None
    topic: TopicName | None
    urgency: int | None
    is_handled: bool

    @classmethod
    def from_record(cls, record: EmailSummaryRecord) -> EmailItemResponse:
        return cls(
            id=record.id,
            gmail_message_id=record.gmail_message_id,
            thread_id=record.thread_id,
            from_name=record.from_name,
            from_email=record.from_email,
            from_domain=record.from_domain,
            subject=record.subject,
            snippet=record.snippet,
            received_at=record.received_at,
            has_unsubscribe=record.has_unsubscribe,
            is_reply_to_me=record.is_reply_to_me,
            gmail_is_unread=record.gmail_is_unread,
            is_read=record.is_read,
            tray=record.tray,
            topic=record.topic,
            urgency=record.urgency,
            is_handled=record.is_handled,
        )


class EmailDetailResponse(EmailItemResponse):
    """Full Email detail including sanitized plain-text `body_clean`."""

    body_clean: str
    synced_at: datetime | None

    @classmethod
    def from_detail_record(cls, record: EmailSummaryRecord) -> EmailDetailResponse:
        return cls(
            id=record.id,
            gmail_message_id=record.gmail_message_id,
            thread_id=record.thread_id,
            from_name=record.from_name,
            from_email=record.from_email,
            from_domain=record.from_domain,
            subject=record.subject,
            snippet=record.snippet,
            received_at=record.received_at,
            has_unsubscribe=record.has_unsubscribe,
            is_reply_to_me=record.is_reply_to_me,
            gmail_is_unread=record.gmail_is_unread,
            is_read=record.is_read,
            tray=record.tray,
            topic=record.topic,
            urgency=record.urgency,
            is_handled=record.is_handled,
            body_clean=record.body_clean,
            synced_at=record.synced_at,
        )


class EmailListResponse(BaseModel):
    """Paginated list of synced Emails ordered newest first."""

    emails: list[EmailItemResponse]
    total: int
    limit: int
    offset: int
