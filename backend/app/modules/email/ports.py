"""Domain ports and persistence/provider contracts owned by the `email` module."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.modules.email.domain import (
    ConnectionStatus,
    EmailActionAuditStatus,
    EmailActionType,
    EmailSyncPhase,
    EmailSyncStatus,
    EmailSyncTriggerType,
    EmailTrayFilter,
    FeedbackKind,
    TopicName,
    TrayName,
    TriageProviderName,
)


@dataclass(frozen=True)
class OAuthTokenBundle:
    """Decrypted Gmail OAuth 2.0 token payload stored encrypted via `SecretBox`."""

    access_token: str
    refresh_token: str | None
    expires_at_iso: str | None
    token_type: str = "Bearer"
    scope: str = ""


@dataclass(frozen=True)
class OAuthExchangeResult:
    """Result of exchanging a Google OAuth authorization code with PKCE."""

    tokens: OAuthTokenBundle
    gmail_address: str | None


@dataclass(frozen=True)
class OAuthRefreshResult:
    """Result of refreshing an expired Gmail OAuth access token."""

    access_token: str
    expires_at_iso: str | None
    refresh_token: str | None = None
    scope: str | None = None


@dataclass(frozen=True)
class EmailConnectionRecord:
    """Persisted Gmail connection state scoped by `owner_id`."""

    id: UUID
    owner_id: UUID
    gmail_address: str | None
    status: ConnectionStatus
    encrypted_tokens: str | None
    scopes: str | None
    last_history_id: str | None
    last_synced_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class EmailSummaryRecord:
    """Read-only Email record with effective Tray/Handled state for cross-module readers."""

    id: UUID
    owner_id: UUID
    gmail_message_id: str
    thread_id: str
    from_name: str
    from_email: str
    from_domain: str
    subject: str
    snippet: str
    body_clean: str
    received_at: datetime
    is_read: bool
    tray: TrayName | None
    topic: TopicName | None
    urgency: int | None
    is_handled: bool
    has_unsubscribe: bool = False
    is_reply_to_me: bool = False
    gmail_is_unread: bool = False
    synced_at: datetime | None = None
    is_personal: float | None = None
    low_confidence: bool = False
    is_calibrated: bool | None = None
    tray_probs: dict[str, float] | None = None
    classification_model: str | None = None
    classification_provider: TriageProviderName | None = None
    predicted_tray: TrayName | None = None
    corrected_tray: TrayName | None = None


@dataclass(frozen=True)
class EmailTriageInput:
    """Normalized plain-text Email fields evaluated by an `EmailClassifier`."""

    from_name: str
    from_email: str
    from_domain: str
    subject: str
    body_clean: str
    snippet: str
    received_at: datetime
    has_unsubscribe: bool = False
    is_reply_to_me: bool = False
    email_id: UUID | None = None


@dataclass(frozen=True)
class TriageResult:
    """4-dimension Email Triage outcome produced by `JevEmailClassifier` or LLM fallback."""

    tray: TrayName
    tray_probs: dict[str, float]
    topic: TopicName
    urgency: int
    is_personal: float
    low_confidence: bool
    is_calibrated: bool
    model: str
    provider: TriageProviderName
    input_tokens: int | None = None


class EmailClassifier(Protocol):
    """Port evaluating a single Email into Tray, Topic, urgency, and is_personal."""

    @property
    def is_configured(self) -> bool: ...

    async def classify(self, email: EmailTriageInput) -> TriageResult: ...


@dataclass(frozen=True)
class EmailTriageStateRecord:
    """Persisted durable background Triage drainer state scoped by `owner_id`."""

    owner_id: UUID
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


@dataclass(frozen=True)
class EmailTriageResetRecord:
    """Summary returned after resetting Triage results and drainer counters."""

    cleared_classifications: int
    cleared_corrections: int
    pending_emails: int
    triage: EmailTriageStateRecord


@dataclass(frozen=True)
class EmailStatsRecord:
    """Aggregated inbox Tray counts, agreement %, token spend, and drainer state."""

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
    latest_sync_run: EmailSyncRunRecord | None
    triage: EmailTriageStateRecord
    active_provider: TriageProviderName | None = None


@dataclass(frozen=True)
class UpsertEmailData:
    """Normalized Email record ready for idempotent persistence."""

    gmail_message_id: str
    thread_id: str
    from_name: str
    from_email: str
    from_domain: str
    subject: str
    snippet: str
    body_clean: str
    received_at: datetime
    has_unsubscribe: bool
    is_reply_to_me: bool
    gmail_is_unread: bool
    synced_at: datetime


@dataclass(frozen=True)
class EmailSyncRunRecord:
    """Persisted Gmail sync run progress and terminal outcome scoped by `owner_id`."""

    id: UUID
    owner_id: UUID
    trigger_type: EmailSyncTriggerType
    status: EmailSyncStatus
    phase: EmailSyncPhase
    fetched_count: int
    total_count: int
    started_at: datetime
    finished_at: datetime | None
    error_summary: str | None


@dataclass(frozen=True)
class EmailSyncAcquisition:
    """Result of attempting to acquire the per-owner Gmail sync run lock."""

    run: EmailSyncRunRecord
    acquired: bool


@dataclass(frozen=True)
class EmailSyncExecutionResult:
    """Outcome returned by `EmailService` sync trigger methods."""

    run: EmailSyncRunRecord
    already_running: bool = False


@dataclass(frozen=True)
class GmailProfile:
    """Gmail `users.getProfile` response subset."""

    email_address: str | None
    history_id: str | None


@dataclass(frozen=True)
class GmailMessageListPage:
    """Gmail `users.messages.list` page containing message IDs and next cursor."""

    message_ids: tuple[str, ...]
    next_page_token: str | None = None


@dataclass(frozen=True)
class GmailHistoryPage:
    """Gmail `users.history.list` page containing added inbox message IDs."""

    added_message_ids: tuple[str, ...]
    latest_history_id: str | None = None
    next_page_token: str | None = None


@dataclass(frozen=True)
class GmailDraftRecord:
    """Live Gmail Draft snapshot including its optimistic version token."""

    draft_id: str
    message_id: str
    thread_id: str | None
    to_emails: tuple[str, ...]
    cc_emails: tuple[str, ...]
    bcc_emails: tuple[str, ...]
    subject: str
    body_text: str
    version_token: str
    updated_at: datetime


@dataclass(frozen=True)
class DraftUpdatePreviewRecord:
    """Preview diff shown to the Owner before clicking Apply on an existing Gmail Draft."""

    draft_id: str
    thread_id: str | None
    base_version: str
    to_emails: tuple[str, ...]
    cc_emails: tuple[str, ...]
    bcc_emails: tuple[str, ...]
    current_subject: str
    proposed_subject: str
    current_body: str
    proposed_body: str


@dataclass(frozen=True)
class GmailSentMessageRecord:
    """Sent Gmail message returned or reconciled after `send_draft` / `send_message`."""

    gmail_message_id: str
    thread_id: str
    label_ids: tuple[str, ...] = ()
    reconciled: bool = False


@dataclass(frozen=True)
class GmailLabelRecord:
    """Gmail label descriptor (`id`, `name`, `label_type`)."""

    id: str
    name: str
    label_type: str = "user"


@dataclass(frozen=True)
class GmailMessageLabelsRecord:
    """Authoritative Gmail label state returned by `messages.modify`."""

    gmail_message_id: str
    thread_id: str | None
    label_ids: tuple[str, ...]


@dataclass(frozen=True)
class GmailTrashedMessageRecord:
    """Gmail message snapshot after reversible move to `TRASH` (never permanent delete)."""

    gmail_message_id: str
    thread_id: str | None
    label_ids: tuple[str, ...]


@dataclass(frozen=True)
class EmailActionAuditRecord:
    """Durable safe audit entry for Wave 2 Gmail write operations (`TOOL-11`)."""

    id: UUID
    owner_id: UUID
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


@dataclass(frozen=True)
class EmailLabelActionResult:
    """Reconciled Gmail label/archive mutation result paired with its audit record."""

    email_id: UUID | None
    gmail_message_id: str
    thread_id: str | None
    added_labels: tuple[str, ...]
    removed_labels: tuple[str, ...]
    current_labels: tuple[str, ...]
    archived: bool
    audit_id: UUID


class GmailReadClient(Protocol):
    """Read-only Gmail REST adapter supporting the 5 permitted `gmail.readonly` methods."""

    async def get_profile(self, *, access_token: str) -> GmailProfile: ...

    async def list_messages(
        self,
        *,
        access_token: str,
        query: str,
        max_results: int,
        page_token: str | None = None,
    ) -> GmailMessageListPage: ...

    async def get_message(self, *, access_token: str, message_id: str) -> dict[str, object]: ...

    async def list_sent_thread_ids(
        self,
        *,
        access_token: str,
        target_thread_ids: Collection[str] | None = None,
        thread_ids: Collection[str] | None = None,
    ) -> set[str]: ...

    async def list_history(
        self,
        *,
        access_token: str,
        start_history_id: str,
        page_token: str | None = None,
    ) -> GmailHistoryPage: ...


class GmailClient(GmailReadClient, Protocol):
    """Full Gmail REST adapter supporting read sync plus scoped Wave 2 draft/label/send/trash."""

    async def create_draft(
        self,
        *,
        access_token: str,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> GmailDraftRecord: ...

    async def update_draft(
        self,
        *,
        access_token: str,
        draft_id: str,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> GmailDraftRecord: ...

    async def get_draft(self, *, access_token: str, draft_id: str) -> GmailDraftRecord: ...

    async def list_drafts(
        self, *, access_token: str, max_results: int = 20
    ) -> list[GmailDraftRecord]: ...

    async def send_draft(
        self,
        *,
        access_token: str,
        draft_id: str,
        idempotency_key: str,
    ) -> GmailSentMessageRecord: ...

    async def send_message(
        self,
        *,
        access_token: str,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
        idempotency_key: str,
    ) -> GmailSentMessageRecord: ...

    async def find_sent_message_by_marker(
        self,
        *,
        access_token: str,
        idempotency_key: str,
    ) -> GmailSentMessageRecord | None: ...

    async def list_labels(self, *, access_token: str) -> list[GmailLabelRecord]: ...

    async def create_label(self, *, access_token: str, name: str) -> GmailLabelRecord: ...

    async def modify_message_labels(
        self,
        *,
        access_token: str,
        gmail_message_id: str,
        add_label_ids: Sequence[str] = (),
        remove_label_ids: Sequence[str] = (),
    ) -> GmailMessageLabelsRecord: ...

    async def trash_message(
        self,
        *,
        access_token: str,
        gmail_message_id: str,
    ) -> GmailTrashedMessageRecord: ...


class GmailOAuthClient(Protocol):
    """Outbound OAuth 2.0 client port for Google token exchange, refresh, and revocation."""

    async def exchange_code(
        self,
        *,
        code: str,
        code_verifier: str,
        redirect_uri: str,
        allow_write_scopes: bool = False,
    ) -> OAuthExchangeResult: ...

    async def refresh_access_token(self, *, refresh_token: str) -> OAuthRefreshResult: ...

    async def revoke_token(self, *, token: str) -> None: ...


class EmailRepository(Protocol):
    """Persistence port owning `email_*` tables scoped strictly by `owner_id`."""

    async def get_connection(self, *, owner_id: UUID) -> EmailConnectionRecord | None: ...

    async def upsert_connection(
        self,
        *,
        owner_id: UUID,
        gmail_address: str | None,
        status: ConnectionStatus,
        encrypted_tokens: str | None,
        scopes: str | None,
        last_error: str | None,
    ) -> EmailConnectionRecord: ...

    async def update_connection_status(
        self,
        *,
        owner_id: UUID,
        status: ConnectionStatus,
        last_error: str | None = None,
        encrypted_tokens: str | None = None,
        update_tokens: bool = False,
    ) -> EmailConnectionRecord | None: ...

    async def update_connection_sync_checkpoint(
        self,
        *,
        owner_id: UUID,
        last_history_id: str | None,
        last_synced_at: datetime,
        gmail_address: str | None = None,
    ) -> EmailConnectionRecord | None: ...

    async def disconnect_connection(
        self,
        *,
        owner_id: UUID,
        purge_data: bool,
    ) -> EmailConnectionRecord | None: ...

    def sync_execution_lock(
        self,
        *,
        owner_id: UUID,
        trigger_type: EmailSyncTriggerType,
        stale_after_seconds: float,
    ) -> AbstractAsyncContextManager[EmailSyncAcquisition]: ...

    async def update_sync_run_progress(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        phase: EmailSyncPhase,
        fetched_count: int,
        total_count: int,
    ) -> EmailSyncRunRecord: ...

    async def complete_sync_run(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        fetched_count: int,
        total_count: int,
    ) -> EmailSyncRunRecord: ...

    async def fail_sync_run(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        error_summary: str,
        fetched_count: int,
        total_count: int,
    ) -> EmailSyncRunRecord: ...

    async def get_latest_sync_run(self, *, owner_id: UUID) -> EmailSyncRunRecord | None: ...

    async def get_oldest_received_at(self, *, owner_id: UUID) -> datetime | None: ...

    async def upsert_emails(
        self,
        *,
        owner_id: UUID,
        emails: Sequence[UpsertEmailData],
    ) -> int: ...

    async def list_emails(
        self,
        *,
        owner_id: UUID,
        tray: EmailTrayFilter | None = None,
        topic: TopicName | None = None,
        include_handled: bool = False,
        handled_only: bool = False,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[EmailSummaryRecord], int]: ...

    async def set_email_read(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
        is_read: bool,
    ) -> EmailSummaryRecord | None: ...

    async def add_email_feedback(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
        kind: FeedbackKind,
        value: str | None,
        created_at: datetime,
    ) -> EmailSummaryRecord | None: ...

    async def mark_tray_handled(
        self,
        *,
        owner_id: UUID,
        tray: TrayName,
        created_at: datetime,
    ) -> tuple[UUID, ...]: ...

    async def get_email_by_id(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
    ) -> EmailSummaryRecord | None: ...

    async def search_emails(
        self,
        *,
        owner_id: UUID,
        query: str,
        limit: int = 20,
    ) -> list[EmailSummaryRecord]: ...

    async def get_email_thread(
        self,
        *,
        owner_id: UUID,
        thread_id: str,
        limit: int = 500,
    ) -> list[EmailSummaryRecord]: ...

    async def count_pending_triage_emails(self, *, owner_id: UUID) -> int: ...

    async def list_unclassified_emails(
        self,
        *,
        owner_id: UUID,
        limit: int = 5,
    ) -> list[EmailSummaryRecord]: ...

    async def save_email_classification(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
        result: TriageResult,
        classified_at: datetime,
    ) -> None: ...

    async def get_triage_state(self, *, owner_id: UUID) -> EmailTriageStateRecord | None: ...

    async def upsert_triage_state(
        self,
        *,
        state: EmailTriageStateRecord,
    ) -> EmailTriageStateRecord: ...

    async def reset_triage(self, *, owner_id: UUID) -> EmailTriageResetRecord: ...

    async def get_email_stats(self, *, owner_id: UUID) -> EmailStatsRecord: ...

    async def get_email_by_gmail_message_id(
        self,
        *,
        owner_id: UUID,
        gmail_message_id: str,
    ) -> EmailSummaryRecord | None: ...

    async def record_action_audit(
        self,
        *,
        owner_id: UUID,
        action_type: EmailActionType,
        status: EmailActionAuditStatus,
        target_email_id: UUID | None = None,
        gmail_message_id: str | None = None,
        gmail_draft_id: str | None = None,
        thread_id: str | None = None,
        approval_id: UUID | None = None,
        safe_summary: Mapping[str, object] | None = None,
        trace_id: str | None = None,
        created_at: datetime | None = None,
    ) -> EmailActionAuditRecord: ...

    async def list_action_audits(
        self,
        *,
        owner_id: UUID,
        limit: int = 50,
    ) -> list[EmailActionAuditRecord]: ...
