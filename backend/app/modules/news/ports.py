"""Typed domain DTOs and consumer-owned ports for the `news` module."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal, Protocol
from uuid import UUID

from app.modules.news.domain import DefaultSourceSeed

SourceType = Literal[
    "rss",
    "hf_papers",
    "hacker_news",
    "github_trending",
    "youtube",
    "reddit",
    "x_kol",
]
ScraperProvider = Literal["x", "reddit"]
CredentialStatusType = Literal["connected", "reauth_required", "not_configured"]
SyncTriggerType = Literal["manual", "scheduled"]
SyncStatusType = Literal["running", "completed", "failed"]


@dataclass(frozen=True)
class StoredScraperCredential:
    """Persisted encrypted scraper credential row scoped by Owner and provider."""

    id: UUID
    owner_id: UUID
    provider: ScraperProvider
    encrypted_payload: str
    cookie_count: int
    status: str
    status_detail: str | None
    last_verified_at: datetime | None
    updated_at: datetime


@dataclass(frozen=True)
class ScraperCredentialRecord:
    """Safe non-secret summary of a scraper provider's authentication status."""

    provider: ScraperProvider
    status: CredentialStatusType
    status_detail: str | None
    cookie_count: int
    last_verified_at: datetime | None
    updated_at: datetime | None


@dataclass(frozen=True)
class SourceRecord:
    """Configured upstream Source read from persistence."""

    id: UUID
    name: str
    source_type: str
    url: str
    category: str
    is_enabled: bool
    config_json: dict[str, object]
    last_fetched_at: datetime | None


@dataclass(frozen=True)
class NewSourceData:
    """Validated custom Source payload ready for persistence."""

    name: str
    source_type: SourceType
    url: str
    category: str
    is_enabled: bool = True
    config_json: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class FetchedCandidate:
    """Normalized, HTML-sanitized candidate produced by a lightweight SourceFetcher."""

    source_id: UUID
    source_type: str
    source_name: str
    canonical_url: str
    url_hash: str
    title: str
    raw_content: str
    simhash: int
    published_at: datetime
    fetched_at: datetime
    metadata_json: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class RecentArticleFingerprint:
    """Lightweight fingerprint used for pre-LLM Stage 1 deduplication."""

    url_hash: str
    simhash: int


@dataclass(frozen=True)
class CurationInput:
    """Untrusted candidate payload passed into the AI curation boundary."""

    title: str
    source_name: str
    published_at: datetime
    raw_content: str


@dataclass(frozen=True)
class CurationResult:
    """Validated structured output produced by the LLM curation workflow."""

    is_ai_related: bool
    importance_score: int
    tags: tuple[str, ...]
    summary: str
    long_summary: str | None

    @property
    def should_persist(self) -> bool:
        return self.is_ai_related and self.importance_score > 0 and bool(self.summary.strip())


@dataclass(frozen=True)
class NewArticleData:
    """Validated curated Article ready for persistence."""

    source_id: UUID
    source_type: str
    source_name: str
    canonical_url: str
    url_hash: str
    simhash: int
    title: str
    raw_content: str
    summary: str
    long_summary: str | None
    tags: tuple[str, ...]
    importance_score: int
    published_at: datetime
    fetched_at: datetime
    metadata_json: dict[str, object] = field(default_factory=dict)
    embedding: tuple[float, ...] | None = None


@dataclass(frozen=True)
class ArticleRecord:
    """Persisted curated Article record."""

    id: UUID
    source_id: UUID | None
    source_type: str
    source_name: str
    canonical_url: str
    url_hash: str
    simhash: int
    title: str
    raw_content: str
    summary: str
    long_summary: str | None
    tags: tuple[str, ...]
    importance_score: int
    signal_heat_count: int
    related_sources_json: tuple[dict[str, str], ...]
    metadata_json: dict[str, object]
    published_at: datetime
    fetched_at: datetime


@dataclass(frozen=True)
class PersistArticlesResult:
    """Outcome of persisting curated Articles including Stage 2 Signal Heat merges."""

    inserted: list[ArticleRecord]
    merged_count: int = 0


@dataclass(frozen=True)
class IngestionRunRecord:
    """Recorded scheduled or manual ingestion sync run."""

    id: UUID
    trigger_type: str
    status: str
    fetched_count: int
    deduplicated_count: int
    curated_count: int
    dropped_count: int
    failed_count: int
    error_summary: str | None
    started_at: datetime
    finished_at: datetime | None
    queued_count: int = 0
    processed_count: int = 0
    progress_stage: str | None = None


@dataclass(frozen=True)
class SyncRunAcquisition:
    """Result of attempting to acquire the exclusive news sync execution lock."""

    run: IngestionRunRecord
    acquired: bool


@dataclass(frozen=True)
class SyncExecutionResult:
    """Outcome of a manual or scheduled sync trigger including overlap indicator."""

    run: IngestionRunRecord
    already_running: bool = False


@dataclass(frozen=True)
class BriefDateCount:
    """Timezone-aware calendar day bucket with curated Article count."""

    brief_date: date
    count: int


@dataclass(frozen=True)
class BriefSourceFacet:
    """Distinct Source option available in a Daily Brief window."""

    id: UUID
    name: str
    source_type: str
    category: str


@dataclass(frozen=True)
class BriefFacets:
    """Available filter dimensions for a Daily Brief window."""

    categories: tuple[str, ...]
    source_types: tuple[str, ...]
    sources: tuple[BriefSourceFacet, ...]
    tags: tuple[str, ...]


class SourceFetcher(Protocol):
    """Port implemented by source-specific HTTP/API fetchers."""

    async def fetch(
        self,
        source: SourceRecord,
        *,
        max_candidates: int,
    ) -> list[FetchedCandidate]: ...


class ArticleCurator(Protocol):
    """Port for curating an untrusted candidate into structured Vietnamese summaries."""

    async def curate(self, candidate: CurationInput) -> CurationResult: ...


class ArticleEmbedder(Protocol):
    """Port for generating 768-d embeddings for curated Articles."""

    @property
    def is_enabled(self) -> bool: ...

    async def embed_article(self, *, summary: str, tags: Sequence[str]) -> list[float] | None: ...


class SourceUrlValidator(Protocol):
    """Port validating outbound Source URLs (including redirect targets) against SSRF."""

    async def validate(self, raw_url: str) -> str: ...


class ScraperCredentialStore(Protocol):
    """Port loading decrypted scraper cookies and reporting expired/revoked sessions."""

    async def load_cookies(self, provider: ScraperProvider) -> list[dict[str, object]]: ...

    async def mark_reauth_required(self, provider: ScraperProvider, *, reason: str) -> None: ...

    async def mark_verified(self, provider: ScraperProvider) -> None: ...


class NewsRepository(Protocol):
    """Persistence port owned by `news` application services."""

    async def seed_default_sources(self, seeds: Sequence[DefaultSourceSeed]) -> int: ...

    async def list_sources(self) -> list[SourceRecord]: ...

    async def create_source(self, data: NewSourceData) -> SourceRecord: ...

    async def update_source(
        self,
        *,
        source_id: UUID,
        name: str | None = None,
        url: str | None = None,
        category: str | None = None,
        is_enabled: bool | None = None,
    ) -> SourceRecord | None: ...

    async def delete_source(self, *, source_id: UUID) -> bool: ...

    async def list_enabled_sources(
        self, *, source_types: Sequence[str] | None = None
    ) -> list[SourceRecord]: ...

    async def list_recent_fingerprints(
        self, *, since_utc: datetime, limit: int = 5000
    ) -> list[RecentArticleFingerprint]: ...

    def sync_execution_lock(
        self,
        *,
        trigger_type: SyncTriggerType,
        stale_after_seconds: float,
    ) -> AbstractAsyncContextManager[SyncRunAcquisition]: ...

    async def create_ingestion_run(
        self, *, trigger_type: SyncTriggerType
    ) -> IngestionRunRecord: ...

    async def update_ingestion_run_progress(
        self,
        run_id: UUID,
        *,
        fetched_count: int,
        deduplicated_count: int,
        curated_count: int,
        dropped_count: int,
        failed_count: int,
    ) -> IngestionRunRecord: ...

    async def complete_ingestion_run(
        self,
        run_id: UUID,
        *,
        fetched_count: int,
        deduplicated_count: int,
        curated_count: int,
        dropped_count: int,
        failed_count: int,
    ) -> IngestionRunRecord: ...

    async def fail_ingestion_run(
        self,
        run_id: UUID,
        *,
        error_summary: str,
        fetched_count: int,
        deduplicated_count: int,
        curated_count: int,
        dropped_count: int,
        failed_count: int,
    ) -> IngestionRunRecord: ...

    async def insert_articles_and_mark_sources(
        self,
        *,
        articles: Sequence[NewArticleData],
        touched_source_ids: Sequence[UUID],
        fetched_at: datetime,
    ) -> PersistArticlesResult: ...

    async def get_latest_ingestion_run(self) -> IngestionRunRecord | None: ...

    async def purge_expired_articles(self, *, cutoff_utc: datetime) -> int: ...

    async def list_brief_dates(self, *, tz_name: str, limit: int = 30) -> list[BriefDateCount]: ...

    async def list_articles_for_window(
        self,
        *,
        start_utc: datetime,
        end_utc: datetime,
        limit: int,
        offset: int,
        source_type: str | None = None,
        category: str | None = None,
        source_id: UUID | None = None,
        tag: str | None = None,
        query: str | None = None,
    ) -> tuple[list[ArticleRecord], int]: ...

    async def get_brief_facets(self, *, start_utc: datetime, end_utc: datetime) -> BriefFacets: ...

    async def get_article_by_id(self, article_id: UUID) -> ArticleRecord | None: ...

    async def search_articles(self, *, query: str, limit: int) -> list[ArticleRecord]: ...

    async def list_trending_repos(self, *, limit: int) -> list[ArticleRecord]: ...

    async def list_scraper_credentials(
        self, *, owner_id: UUID
    ) -> list[StoredScraperCredential]: ...

    async def get_scraper_credential(
        self, *, owner_id: UUID, provider: ScraperProvider
    ) -> StoredScraperCredential | None: ...

    async def upsert_scraper_credential(
        self,
        *,
        owner_id: UUID,
        provider: ScraperProvider,
        encrypted_payload: str,
        cookie_count: int,
        status: str,
        status_detail: str | None,
        last_verified_at: datetime | None,
    ) -> StoredScraperCredential: ...

    async def update_scraper_credential_status(
        self,
        *,
        owner_id: UUID,
        provider: ScraperProvider,
        status: str,
        status_detail: str | None,
        last_verified_at: datetime | None = None,
    ) -> None: ...

    async def delete_scraper_credential(
        self, *, owner_id: UUID, provider: ScraperProvider
    ) -> bool: ...
