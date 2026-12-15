"""Protocol ports and DTOs for Wave 1 News, Email, Jobs, and Web Search tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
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
