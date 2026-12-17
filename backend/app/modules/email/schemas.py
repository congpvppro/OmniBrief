"""Pydantic HTTP request and response DTOs for the `email` module."""

from __future__ import annotations

import re
from datetime import datetime
from typing import TypedDict
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.email.domain import (
    TRAYS,
    ConnectionStatus,
    EmailActionAuditStatus,
    EmailActionType,
    EmailSyncMode,
    EmailSyncPhase,
    EmailSyncStatus,
    EmailSyncTriggerType,
    FeedbackKind,
    GmailOAuthScopeMode,
    TopicName,
    TrayName,
    TriageProviderName,
)
from app.modules.email.ports import (
    EmailActionAuditRecord,
    EmailStatsRecord,
    EmailSummaryRecord,
    EmailSyncRunRecord,
    EmailTriageResetRecord,
    EmailTriageStateRecord,
    GmailDraftRecord,
)
from app.modules.email.service import EmailConnectionView


class EmailConnectionResponse(BaseModel):
    """Public Gmail connection status response omitting all OAuth token material."""

    status: ConnectionStatus
    gmail_address: str | None
    scopes: list[str]
    last_synced_at: datetime | None
    last_error: str | None
    oauth_configured: bool
    can_write: bool = False
    can_compose: bool = False
    can_modify: bool = False
    write_scope_notice: str | None = None

    @classmethod
    def from_view(cls, view: EmailConnectionView) -> EmailConnectionResponse:
        return cls(
            status=view.status,
            gmail_address=view.gmail_address,
            scopes=list(view.scopes),
            last_synced_at=view.last_synced_at,
            last_error=view.last_error,
            oauth_configured=view.oauth_configured,
            can_write=view.can_write,
            can_compose=view.can_compose,
            can_modify=view.can_modify,
            write_scope_notice=view.write_scope_notice,
        )


class OAuthStartRequest(BaseModel):
    """Optional scope mode selector for `/api/v1/email/oauth/start`."""

    model_config = ConfigDict(extra="forbid")

    scope_mode: GmailOAuthScopeMode = "readonly"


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


class _EmailItemFields(TypedDict):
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
    effective_tray: TrayName | None
    predicted_tray: TrayName | None
    corrected_tray: TrayName | None
    topic: TopicName | None
    urgency: int | None
    is_handled: bool
    is_personal: float | None
    low_confidence: bool
    is_calibrated: bool | None
    tray_probs: dict[str, float] | None


def _email_item_fields(record: EmailSummaryRecord) -> _EmailItemFields:
    return {
        "id": record.id,
        "gmail_message_id": record.gmail_message_id,
        "thread_id": record.thread_id,
        "from_name": record.from_name,
        "from_email": record.from_email,
        "from_domain": record.from_domain,
        "subject": record.subject,
        "snippet": record.snippet,
        "received_at": record.received_at,
        "has_unsubscribe": record.has_unsubscribe,
        "is_reply_to_me": record.is_reply_to_me,
        "gmail_is_unread": record.gmail_is_unread,
        "is_read": record.is_read,
        "tray": record.tray,
        "effective_tray": record.tray,
        "predicted_tray": record.predicted_tray,
        "corrected_tray": record.corrected_tray,
        "topic": record.topic,
        "urgency": record.urgency,
        "is_handled": record.is_handled,
        "is_personal": record.is_personal,
        "low_confidence": record.low_confidence,
        "is_calibrated": record.is_calibrated,
        "tray_probs": dict(record.tray_probs) if record.tray_probs is not None else None,
    }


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
    effective_tray: TrayName | None = None
    predicted_tray: TrayName | None = None
    corrected_tray: TrayName | None = None
    topic: TopicName | None
    urgency: int | None
    is_handled: bool
    is_personal: float | None = None
    low_confidence: bool = False
    is_calibrated: bool | None = None
    tray_probs: dict[str, float] | None = None

    @classmethod
    def from_record(cls, record: EmailSummaryRecord) -> EmailItemResponse:
        return cls(**_email_item_fields(record))


class EmailDetailResponse(EmailItemResponse):
    """Full Email detail including sanitized plain-text `body_clean`."""

    body_clean: str
    synced_at: datetime | None

    @classmethod
    def from_detail_record(cls, record: EmailSummaryRecord) -> EmailDetailResponse:
        return cls(
            **_email_item_fields(record),
            body_clean=record.body_clean,
            synced_at=record.synced_at,
        )


class EmailReadRequest(BaseModel):
    """Request payload for updating local PostgreSQL `is_read` state."""

    is_read: bool = True


class EmailFeedbackRequest(BaseModel):
    """Append-only Owner feedback payload for Tray corrections and Handled toggles."""

    kind: FeedbackKind
    value: str | None = None

    @model_validator(mode="after")
    def _validate_kind_and_value(self) -> EmailFeedbackRequest:
        if self.kind == "corrected_tray":
            if self.value not in TRAYS:
                raise ValueError(
                    "value must be one of needs_reply, updates, promotional, sales, spam "
                    "when kind is 'corrected_tray'."
                )
        elif self.value is not None:
            raise ValueError("value must be null when kind is 'handled' or 'unhandled'.")
        return self


class MarkTrayHandledResponse(BaseModel):
    """Response payload returning affected Email IDs so UI Undo is deterministic."""

    tray: TrayName
    count: int
    email_ids: list[UUID]


class EmailListResponse(BaseModel):
    """Paginated list of synced Emails ordered newest first."""

    emails: list[EmailItemResponse]
    total: int
    limit: int
    offset: int


class EmailTriageStateResponse(BaseModel):
    """Serialized durable Triage drainer state and rate-limit cooldown metadata."""

    active: bool
    rate_limited: bool
    next_retry_at: datetime | None
    last_tick_at: datetime | None
    run_started_at: datetime | None
    run_finished_at: datetime | None
    run_classified: int
    run_failed: int
    run_total: int
    run_input_tokens: int
    last_error: str | None
    updated_at: datetime

    @classmethod
    def from_record(cls, record: EmailTriageStateRecord) -> EmailTriageStateResponse:
        return cls(
            active=record.active,
            rate_limited=record.rate_limited,
            next_retry_at=record.next_retry_at,
            last_tick_at=record.last_tick_at,
            run_started_at=record.run_started_at,
            run_finished_at=record.run_finished_at,
            run_classified=record.run_classified,
            run_failed=record.run_failed,
            run_total=record.run_total,
            run_input_tokens=record.run_input_tokens,
            last_error=record.last_error,
            updated_at=record.updated_at,
        )


class EmailTriageResetResponse(BaseModel):
    """Response payload returned after clearing Triage predictions and corrections."""

    cleared_classifications: int
    cleared_corrections: int
    pending_emails: int
    triage: EmailTriageStateResponse

    @classmethod
    def from_record(cls, record: EmailTriageResetRecord) -> EmailTriageResetResponse:
        return cls(
            cleared_classifications=record.cleared_classifications,
            cleared_corrections=record.cleared_corrections,
            pending_emails=record.pending_emails,
            triage=EmailTriageStateResponse.from_record(record.triage),
        )


class EmailStatsResponse(BaseModel):
    """Aggregated Email Tray counts, agreement %, token spend, and drainer state."""

    needs_reply: int
    updates: int
    promotional: int
    sales: int
    spam: int
    pending: int
    done: int
    classified: int
    corrected: int
    agreement: float | None
    estimated_usd: float
    total_input_tokens: int
    latest_sync_run: EmailSyncRunResponse | None
    triage: EmailTriageStateResponse
    active_provider: TriageProviderName | None = None

    @classmethod
    def from_record(cls, record: EmailStatsRecord) -> EmailStatsResponse:
        return cls(
            needs_reply=record.needs_reply,
            updates=record.updates,
            promotional=record.promotional,
            sales=record.sales,
            spam=record.spam,
            pending=record.pending,
            done=record.done,
            classified=record.classified,
            corrected=record.corrected,
            agreement=record.agreement,
            estimated_usd=record.estimated_usd,
            total_input_tokens=record.total_input_tokens,
            latest_sync_run=(
                EmailSyncRunResponse.from_record(record.latest_sync_run)
                if record.latest_sync_run is not None
                else None
            ),
            triage=EmailTriageStateResponse.from_record(record.triage),
            active_provider=record.active_provider,
        )


_SAFE_GMAIL_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _validate_no_crlf(value: str, *, field_name: str) -> str:
    if "\r" in value or "\n" in value:
        raise ValueError(f"{field_name} must not contain CR or LF newline characters.")
    return value


def _validate_recipient_list(emails: list[str], *, field_name: str) -> list[str]:
    cleaned: list[str] = []
    for raw in emails:
        item = raw.strip()
        if not item:
            continue
        _validate_no_crlf(item, field_name=field_name)
        if "@" not in item or any(ch.isspace() for ch in item) or len(item) > 254:
            raise ValueError(f"Invalid email address in {field_name}: `{item[:64]}`.")
        cleaned.append(item)
    return cleaned


def _validate_optional_gmail_id(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if ".." in cleaned or not _SAFE_GMAIL_ID_RE.match(cleaned):
        raise ValueError(f"Invalid {field_name} format.")
    return cleaned


class CreateGmailDraftRequest(BaseModel):
    """Validated payload to create a Gmail Draft."""

    model_config = ConfigDict(extra="forbid")

    to_emails: list[str] = Field(min_length=1, max_length=20)
    cc_emails: list[str] = Field(default_factory=list, max_length=20)
    bcc_emails: list[str] = Field(default_factory=list, max_length=20)
    subject: str = Field(min_length=1, max_length=300)
    body_text: str = Field(min_length=1, max_length=20000)
    thread_id: str | None = Field(default=None, max_length=128)

    @field_validator("to_emails", "cc_emails", "bcc_emails")
    @classmethod
    def _check_recipients(cls, value: list[str], info: object) -> list[str]:
        fname = getattr(info, "field_name", "recipients")
        return _validate_recipient_list(value, field_name=str(fname))

    @field_validator("subject")
    @classmethod
    def _check_subject(cls, value: str) -> str:
        return _validate_no_crlf(value, field_name="subject")

    @field_validator("thread_id")
    @classmethod
    def _check_thread_id(cls, value: str | None) -> str | None:
        return _validate_optional_gmail_id(value, field_name="thread_id")


class ApplyGmailDraftRequest(BaseModel):
    """Version-checked payload to update an existing Gmail Draft via Apply button."""

    model_config = ConfigDict(extra="forbid")

    expected_version: str = Field(min_length=4, max_length=64)
    to_emails: list[str] = Field(min_length=1, max_length=20)
    cc_emails: list[str] = Field(default_factory=list, max_length=20)
    bcc_emails: list[str] = Field(default_factory=list, max_length=20)
    subject: str = Field(default="", max_length=300)
    body_text: str = Field(min_length=1, max_length=20000)
    thread_id: str | None = Field(default=None, max_length=128)

    @field_validator("to_emails", "cc_emails", "bcc_emails")
    @classmethod
    def _check_recipients(cls, value: list[str], info: object) -> list[str]:
        fname = getattr(info, "field_name", "recipients")
        return _validate_recipient_list(value, field_name=str(fname))

    @field_validator("subject")
    @classmethod
    def _check_subject(cls, value: str) -> str:
        return _validate_no_crlf(value, field_name="subject")

    @field_validator("thread_id")
    @classmethod
    def _check_thread_id(cls, value: str | None) -> str | None:
        return _validate_optional_gmail_id(value, field_name="thread_id")


class GmailDraftResponse(BaseModel):
    """Serialized Gmail Draft snapshot with optimistic version token."""

    draft_id: str
    message_id: str
    thread_id: str | None
    to_emails: list[str]
    cc_emails: list[str]
    bcc_emails: list[str]
    subject: str
    body_text: str
    version_token: str
    updated_at: datetime

    @classmethod
    def from_record(cls, record: GmailDraftRecord) -> GmailDraftResponse:
        return cls(
            draft_id=record.draft_id,
            message_id=record.message_id,
            thread_id=record.thread_id,
            to_emails=list(record.to_emails),
            cc_emails=list(record.cc_emails),
            bcc_emails=list(record.bcc_emails),
            subject=record.subject,
            body_text=record.body_text,
            version_token=record.version_token,
            updated_at=record.updated_at,
        )


class EmailActionAuditItemResponse(BaseModel):
    """Safe serialized Wave 2 Gmail action audit log item."""

    id: UUID
    action_type: EmailActionType
    target_email_id: UUID | None
    gmail_message_id: str | None
    gmail_draft_id: str | None
    thread_id: str | None
    approval_id: UUID | None
    status: EmailActionAuditStatus
    safe_summary: dict[str, object]
    trace_id: str | None
    created_at: datetime

    @classmethod
    def from_record(cls, record: EmailActionAuditRecord) -> EmailActionAuditItemResponse:
        return cls(
            id=record.id,
            action_type=record.action_type,
            target_email_id=record.target_email_id,
            gmail_message_id=record.gmail_message_id,
            gmail_draft_id=record.gmail_draft_id,
            thread_id=record.thread_id,
            approval_id=record.approval_id,
            status=record.status,
            safe_summary=dict(record.safe_summary),
            trace_id=record.trace_id,
            created_at=record.created_at,
        )


class EmailActionAuditListResponse(BaseModel):
    """List of recent Wave 2 Gmail write audit entries."""

    audits: list[EmailActionAuditItemResponse]
