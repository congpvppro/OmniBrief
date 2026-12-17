"""Protocol ports and DTOs for Wave 1 News, Email, Jobs, and Web Search tools."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID


@dataclass(frozen=True)
class NewsArticleItem:
    """Summary DTO of an AI News Article safe for Assistant tools."""

    id: UUID
    title: str
    source_name: str
    source_type: str
    summary: str
    canonical_url: str
    tags: tuple[str, ...]
    importance_score: int
    signal_heat_count: int
    published_at: datetime


@dataclass(frozen=True)
class NewsArticleFull(NewsArticleItem):
    """Full AI News Article DTO including sanitized `raw_content`."""

    long_summary: str | None = None
    raw_content: str = ""


@dataclass(frozen=True)
class TrendingRepoItem:
    """Trending GitHub repository DTO collected by AI News."""

    id: UUID
    title: str
    canonical_url: str
    summary: str
    tags: tuple[str, ...]
    importance_score: int
    published_at: datetime
    repo_full_name: str | None = None
    language: str | None = None
    stars: int | None = None
    stars_today: int | None = None
    forks: int | None = None


@dataclass(frozen=True)
class EmailItem:
    """Sanitized Email DTO exposed by read-only Email tools."""

    id: UUID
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
    tray: str | None
    topic: str | None
    urgency: int | None
    is_handled: bool


@dataclass(frozen=True)
class EmailThreadItem:
    """Chronological Email thread DTO."""

    thread_id: str
    messages: tuple[EmailItem, ...] = ()


@dataclass(frozen=True)
class JobItem:
    """Summary DTO of a Job Posting."""

    id: UUID
    primary_board: str
    apply_url: str
    title: str
    company: str
    location_raw: str | None
    role_category: str
    work_mode: str
    seniority: str
    employment_type: str
    salary_min: int | None
    salary_max: int | None
    salary_currency: str | None
    salary_raw: str | None
    skills: tuple[str, ...]
    status: str
    is_expired: bool
    expires_at: datetime | None = None
    posted_at: datetime | None = None


@dataclass(frozen=True)
class JobDetailItem(JobItem):
    """Full sanitized Job Posting DTO including `description_clean` and provenance."""

    description_clean: str = ""
    seen_sources: tuple[dict[str, object], ...] = ()


@dataclass(frozen=True)
class WebSearchHit:
    """Public web search hit returned by Tavily."""

    title: str
    url: str
    content: str
    score: float = 0.5
    published_date: str | None = None
    raw_metadata: dict[str, object] = field(default_factory=dict)


class NewsPort(Protocol):
    """Port delegating News queries to the owning backend facade."""

    async def search_news(
        self, *, owner_id: UUID, query: str, limit: int = 10
    ) -> list[NewsArticleItem]: ...

    async def get_article_detail(
        self, *, owner_id: UUID, article_id: UUID
    ) -> NewsArticleFull | None: ...

    async def list_trending_repos(
        self, *, owner_id: UUID, limit: int = 10
    ) -> list[TrendingRepoItem]: ...


class EmailReadPort(Protocol):
    """Port delegating read-only Email queries to the owning backend facade."""

    async def search_emails(
        self,
        *,
        owner_id: UUID,
        query: str,
        limit: int = 10,
        include_spam: bool = False,
    ) -> list[EmailItem]: ...

    async def get_email_thread(
        self, *, owner_id: UUID, thread_id: str
    ) -> EmailThreadItem | None: ...


class JobsPort(Protocol):
    """Port delegating Job Scout reads and `saved` bookmarking to the owning facade."""

    async def search_jobs(
        self,
        *,
        owner_id: UUID,
        query: str = "",
        role_category: str | None = None,
        work_mode: str | None = None,
        limit: int = 10,
    ) -> list[JobItem]: ...

    async def get_job_detail(self, *, owner_id: UUID, posting_id: UUID) -> JobDetailItem | None: ...

    async def get_job_by_url(self, *, owner_id: UUID, apply_url: str) -> JobDetailItem | None: ...

    async def bookmark_job(self, *, owner_id: UUID, posting_id: UUID) -> JobItem: ...


class WebSearchPort(Protocol):
    """Port for public Tavily web search fallback (never permitted for private corpora)."""

    @property
    def is_configured(self) -> bool: ...

    async def search(self, *, query: str, max_results: int = 5) -> list[WebSearchHit]: ...


@dataclass(frozen=True)
class MasterCvItem:
    """Read-only Master CV DTO exposed to Assistant CV tools."""

    id: UUID
    title: str
    content_markdown: str
    source_format: str
    source_filename: str | None
    content_hash: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class TailoredCvDiffItem:
    """Structured explanation of a single Tailored CV modification."""

    section: str
    change_type: Literal["reworded", "reordered", "emphasized", "condensed", "added_confirmed"]
    before: str
    after: str
    rationale: str
    grounded_in: Literal["master_cv", "owner_confirmed"] = "master_cv"


@dataclass(frozen=True)
class TailoredCvItem:
    """Persisted Job-specific Tailored CV DTO."""

    id: UUID
    job_posting_id: UUID
    master_cv_id: UUID
    master_cv_hash: str
    job_title: str
    company: str
    tailored_markdown: str
    diffs: tuple[TailoredCvDiffItem, ...] = ()
    match_summary: dict[str, object] = field(default_factory=dict)
    confirmed_facts: tuple[str, ...] = ()
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CvPort(Protocol):
    """Port enforcing read-only Master CV access and Tailored CV creation (`ARC-04`)."""

    async def get_master_cv(self, *, owner_id: UUID) -> MasterCvItem | None: ...

    async def save_tailored_cv(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID,
        job_title: str,
        company: str,
        tailored_markdown: str,
        diffs: list[TailoredCvDiffItem],
        match_summary: dict[str, object],
        confirmed_facts: list[str] | None = None,
    ) -> TailoredCvItem: ...

    async def list_tailored_cvs(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID | None = None,
        limit: int = 20,
    ) -> list[TailoredCvItem]: ...


@dataclass(frozen=True)
class EmailWriteCapability:
    """Gmail OAuth permission state for Wave 2 write tools."""

    status: str
    can_write: bool
    can_compose: bool
    can_modify: bool
    scopes: tuple[str, ...] = ()
    write_scope_notice: str | None = None


@dataclass(frozen=True)
class EmailDraftItem:
    """Live Gmail Draft DTO returned by `create_or_update_email_draft`."""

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
class EmailDraftUpdatePreview:
    """Preview diff returned before Owner clicks Apply to update an existing Gmail Draft."""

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
class EmailSendResult:
    """Result of executing an approved `send_email` action."""

    gmail_message_id: str
    thread_id: str
    label_ids: tuple[str, ...] = ()
    reconciled: bool = False


@dataclass(frozen=True)
class EmailLabelArchiveResult:
    """Reconciled result of `label_or_archive_email`."""

    email_id: UUID | None
    gmail_message_id: str
    thread_id: str | None
    added_labels: tuple[str, ...]
    removed_labels: tuple[str, ...]
    current_labels: tuple[str, ...]
    archived: bool
    audit_id: UUID


@dataclass(frozen=True)
class EmailTrashResult:
    """Result of moving an Email to Gmail Trash after HITL approval (never permanent delete)."""

    gmail_message_id: str
    thread_id: str | None
    label_ids: tuple[str, ...]


@dataclass(frozen=True)
class PendingApprovalItem:
    """Durable Approval Request record synchronized with backend `pending_approvals`."""

    id: UUID
    owner_id: UUID
    session_id: UUID
    run_id: str
    thread_id: str
    tool_name: str
    args: dict[str, Any]
    args_hash: str
    preview: dict[str, Any]
    target_version: str | None
    idempotency_key: str
    status: str
    expires_at: datetime
    execution_result: dict[str, Any] | None = None
    error_detail: str | None = None


@dataclass(frozen=True)
class ApprovalClaimResult:
    """Atomic execution claim result preventing duplicate dispatch across replays/restarts."""

    approval: PendingApprovalItem
    should_execute: bool
    reason: str = ""


class EmailWritePort(Protocol):
    """Port delegating Wave 2 Gmail write operations to `email` facade (`ARC-04`)."""

    async def get_write_capability(self, *, owner_id: UUID) -> EmailWriteCapability: ...

    async def get_email_for_action(
        self, *, owner_id: UUID, email_id_or_gmail_id: str
    ) -> EmailItem: ...

    async def create_draft(
        self,
        *,
        owner_id: UUID,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> EmailDraftItem: ...

    async def get_draft(self, *, owner_id: UUID, draft_id: str) -> EmailDraftItem: ...

    async def preview_draft_update(
        self,
        *,
        owner_id: UUID,
        draft_id: str,
        to_emails: Sequence[str] | None = None,
        subject: str | None = None,
        body_text: str | None = None,
        thread_id: str | None = None,
        cc_emails: Sequence[str] | None = None,
        bcc_emails: Sequence[str] | None = None,
    ) -> EmailDraftUpdatePreview: ...

    async def apply_draft_update(
        self,
        *,
        owner_id: UUID,
        draft_id: str,
        expected_version: str,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> EmailDraftItem: ...

    async def send_email_approved(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        idempotency_key: str,
        draft_id: str | None = None,
        expected_draft_version: str | None = None,
        to_emails: Sequence[str] = (),
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
        subject: str = "",
        body_text: str = "",
        thread_id: str | None = None,
    ) -> EmailSendResult: ...

    async def label_or_archive_email(
        self,
        *,
        owner_id: UUID,
        email_id_or_gmail_id: str,
        add_labels: Sequence[str] = (),
        remove_labels: Sequence[str] = (),
        archive: bool = False,
    ) -> EmailLabelArchiveResult: ...

    async def trash_email_approved(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        email_id_or_gmail_id: str,
    ) -> EmailTrashResult: ...


class ApprovalPort(Protocol):
    """Port managing durable HITL `pending_approvals` state across graph suspend/resume."""

    async def create_or_get_pending_approval(
        self,
        *,
        owner_id: UUID,
        session_id: UUID,
        run_id: str,
        thread_id: str,
        tool_name: str,
        args: dict[str, Any],
        args_hash: str,
        preview: dict[str, Any],
        target_version: str | None,
        idempotency_key: str,
        expires_at: datetime,
    ) -> PendingApprovalItem: ...

    async def get_approval(
        self, *, owner_id: UUID, approval_id: UUID
    ) -> PendingApprovalItem | None: ...

    async def get_approval_by_idempotency_key(
        self, *, owner_id: UUID, idempotency_key: str
    ) -> PendingApprovalItem | None: ...

    async def claim_for_execution(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        expected_args_hash: str,
    ) -> ApprovalClaimResult: ...

    async def mark_executed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        result: dict[str, Any],
    ) -> PendingApprovalItem | None: ...

    async def mark_failed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        error_detail: str,
    ) -> PendingApprovalItem | None: ...

    async def mark_rejected(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        reason: str = "",
    ) -> PendingApprovalItem | None: ...

    async def mark_expired(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
    ) -> PendingApprovalItem | None: ...
