"""Shared pytest helpers and in-memory boundary fakes for OmniBrief backend tests."""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import SecretStr

from app.core.config import (
    EmailSettings,
    EmbeddingSettings,
    GmailOAuthSettings,
    JevSettings,
    LlmSettings,
    Settings,
)
from app.infrastructure.database.session import DatabaseHealthStatus
from app.modules.email.domain import (
    GMAIL_READONLY_SCOPE,
    GMAIL_WRITE_SCOPES,
    TRAYS,
    ConnectionStatus,
    EmailActionAuditStatus,
    EmailActionType,
    EmailSyncPhase,
    EmailSyncTriggerType,
    EmailTrayFilter,
    FeedbackKind,
    TopicName,
    TrayName,
    compute_agreement_ratio,
    compute_draft_version_token,
    estimate_triage_cost_usd,
)
from app.modules.email.errors import (
    EmailNotFoundError,
    GmailDraftNotFoundError,
    GmailHistoryExpiredError,
    GmailInvalidGrantError,
    GmailOAuthScopeError,
    GmailSendTimeoutError,
)
from app.modules.email.ports import (
    EmailActionAuditRecord,
    EmailConnectionRecord,
    EmailStatsRecord,
    EmailSummaryRecord,
    EmailSyncAcquisition,
    EmailSyncRunRecord,
    EmailTriageInput,
    EmailTriageResetRecord,
    EmailTriageStateRecord,
    GmailDraftRecord,
    GmailHistoryPage,
    GmailLabelRecord,
    GmailMessageLabelsRecord,
    GmailMessageListPage,
    GmailProfile,
    GmailSentMessageRecord,
    GmailTrashedMessageRecord,
    OAuthExchangeResult,
    OAuthRefreshResult,
    OAuthTokenBundle,
    TriageResult,
    UpsertEmailData,
)
from app.modules.jobs.domain import (
    JobPostingStatus,
    JobSyncTriggerType,
)
from app.modules.jobs.ports import (
    BoardFetchResult,
    JobFacetCount,
    JobPostingFacets,
    JobPostingFilters,
    JobPostingRecord,
    JobSyncAcquisition,
    JobSyncRunRecord,
    JobWatchRecord,
    NewJobWatchData,
    PersistJobPostingsResult,
    PruneExpiredPostingsResult,
    RawJobCandidate,
    UpdateJobWatchData,
    UpsertJobPostingData,
)
from app.modules.jobs.repository import (
    is_missing_from_completed_ats,
    merge_seen_sources,
    merge_unique_strings,
    normalize_ats_board_url,
)
from app.modules.news.domain import (
    DefaultSourceSeed,
    canonicalize_url,
    cosine_similarity,
    is_semantic_duplicate,
)
from app.modules.news.errors import DuplicateSourceUrlError
from app.modules.news.ports import (
    ArticleRecord,
    BriefDateCount,
    BriefFacets,
    BriefSourceFacet,
    IngestionRunRecord,
    NewArticleData,
    NewSourceData,
    PersistArticlesResult,
    RecentArticleFingerprint,
    ScraperProvider,
    SourceRecord,
    StoredScraperCredential,
    SyncRunAcquisition,
    SyncTriggerType,
)

DEFAULT_TEST_OWNER_ID = UUID("00000000-0000-0000-0000-000000000001")


def make_test_settings(**overrides: object) -> Settings:
    """Build deterministic Settings for tests without reading any `.env` file."""
    defaults: dict[str, object] = {
        "_env_file": None,
        "env": "test",
        "cors_origins": "http://localhost:5173",
        "database_url": SecretStr(
            "postgresql+asyncpg://omnibrief:test@localhost:5432/omnibrief_test"
        ),
        "owner_id": DEFAULT_TEST_OWNER_ID,
        "owner_email": "owner@omnibrief.local",
        "owner_password": SecretStr("correct-horse-battery-staple"),
        "secret_key": SecretStr("test-secret-key-at-least-32-bytes-long!!"),
        "session_cookie_name": "omnibrief_session",
        "session_ttl_seconds": 3600,
        "session_cookie_secure": False,
        "dev_auto_login": False,
        "timezone": "Asia/Ho_Chi_Minh",
        "news_scheduler_enabled": False,
        "email_scheduler_enabled": False,
        "jobs_scheduler_enabled": False,
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


def make_test_llm_settings(**overrides: object) -> LlmSettings:
    """Build deterministic LlmSettings without reading `.env`."""
    defaults: dict[str, object] = {
        "_env_file": None,
        "base_url": "https://api.groq.com/openai/v1",
        "api_key": SecretStr("gsk_test_key"),
        "model": "llama-3.3-70b-versatile",
    }
    defaults.update(overrides)
    return LlmSettings(**defaults)  # type: ignore[arg-type]


def make_test_embedding_settings(
    api_key: str | SecretStr | None = None,
    **overrides: object,
) -> EmbeddingSettings:
    """Build deterministic EmbeddingSettings without reading `.env`."""
    resolved_key = (
        api_key if isinstance(api_key, SecretStr) or api_key is None else SecretStr(api_key)
    )
    defaults: dict[str, object] = {
        "_env_file": None,
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "api_key": resolved_key,
        "model": "gemini-embedding-001",
        "dimensions": 768,
    }
    defaults.update(overrides)
    return EmbeddingSettings(**defaults)  # type: ignore[arg-type]


def make_test_gmail_oauth_settings(**overrides: object) -> GmailOAuthSettings:
    """Build deterministic GmailOAuthSettings without reading `.env`."""
    defaults: dict[str, object] = {
        "_env_file": None,
        "client_id": "test-gmail-client-id",
        "client_secret": SecretStr("test-gmail-client-secret"),
        "redirect_uri": "http://localhost:8000/api/v1/email/oauth/callback",
        "frontend_redirect_url": "http://localhost:5173/?tab=emails",
    }
    defaults.update(overrides)
    return GmailOAuthSettings(**defaults)  # type: ignore[arg-type]


def make_test_jev_settings(
    api_key: str | SecretStr | None = None,
    **overrides: object,
) -> JevSettings:
    """Build deterministic JevSettings without reading `.env`."""
    resolved_key = (
        api_key if isinstance(api_key, SecretStr) or api_key is None else SecretStr(api_key)
    )
    defaults: dict[str, object] = {
        "_env_file": None,
        "base_url": "https://ai-gateway.vercel.sh/typesafe/v1/systemone",
        "api_key": resolved_key,
        "model": "typesafe-ai/jev",
    }
    defaults.update(overrides)
    return JevSettings(**defaults)  # type: ignore[arg-type]


def make_test_email_settings(**overrides: object) -> EmailSettings:
    """Build deterministic EmailSettings without reading `.env`."""
    defaults: dict[str, object] = {
        "_env_file": None,
        "classifier_provider": "auto",
    }
    defaults.update(overrides)
    return EmailSettings(**defaults)  # type: ignore[arg-type]


class FakeDatabaseHealthChecker:
    """Injectable fake at the DB health port to simulate live/unhealthy PostgreSQL states."""

    def __init__(
        self,
        *,
        ok: bool = True,
        pgvector_enabled: bool = True,
        error: Exception | None = None,
    ) -> None:
        self._ok = ok
        self._pgvector_enabled = pgvector_enabled
        self._error = error

    async def check(self) -> DatabaseHealthStatus:
        if self._error is not None:
            raise self._error
        return DatabaseHealthStatus(ok=self._ok, pgvector_enabled=self._pgvector_enabled)


class InMemoryNewsRepository:
    """In-memory fake at the NewsRepository port preserving uniqueness and window invariants."""

    def __init__(self, initial_sources: Sequence[SourceRecord] = ()) -> None:
        self.sources: dict[UUID, SourceRecord] = {src.id: src for src in initial_sources}
        self.articles: dict[UUID, ArticleRecord] = {}
        self.embeddings: dict[UUID, tuple[float, ...]] = {}
        self.runs: list[IngestionRunRecord] = []
        self.scraper_credentials: dict[tuple[UUID, ScraperProvider], StoredScraperCredential] = {}
        self._sync_lock_held: bool = False

    async def seed_default_sources(self, seeds: Sequence[DefaultSourceSeed]) -> int:
        existing_urls = {canonicalize_url(src.url) for src in self.sources.values()}
        inserted = 0
        for seed in seeds:
            canonical = canonicalize_url(seed.url)
            if canonical in existing_urls:
                continue
            existing_urls.add(canonical)
            src = SourceRecord(
                id=uuid4(),
                name=seed.name,
                source_type=seed.source_type,
                url=canonical,
                category=seed.category,
                is_enabled=seed.is_enabled,
                config_json={},
                last_fetched_at=None,
            )
            self.sources[src.id] = src
            inserted += 1
        return inserted

    async def list_sources(self) -> list[SourceRecord]:
        return sorted(self.sources.values(), key=lambda src: (src.name.lower(), str(src.id)))

    async def create_source(self, data: NewSourceData) -> SourceRecord:
        if any(src.url == data.url for src in self.sources.values()):
            raise DuplicateSourceUrlError("A Source with this URL already exists.")
        created = SourceRecord(
            id=uuid4(),
            name=data.name,
            source_type=data.source_type,
            url=data.url,
            category=data.category,
            is_enabled=data.is_enabled,
            config_json=dict(data.config_json),
            last_fetched_at=None,
        )
        self.sources[created.id] = created
        return created

    async def update_source(
        self,
        *,
        source_id: UUID,
        name: str | None = None,
        url: str | None = None,
        category: str | None = None,
        is_enabled: bool | None = None,
    ) -> SourceRecord | None:
        current = self.sources.get(source_id)
        if current is None:
            return None
        if url is not None and any(
            src.url == url and src.id != source_id for src in self.sources.values()
        ):
            raise DuplicateSourceUrlError("A Source with this URL already exists.")
        updated = SourceRecord(
            id=current.id,
            name=name if name is not None else current.name,
            source_type=current.source_type,
            url=url if url is not None else current.url,
            category=category if category is not None else current.category,
            is_enabled=is_enabled if is_enabled is not None else current.is_enabled,
            config_json=current.config_json,
            last_fetched_at=current.last_fetched_at,
        )
        self.sources[source_id] = updated
        return updated

    async def delete_source(self, *, source_id: UUID) -> bool:
        return self.sources.pop(source_id, None) is not None

    async def list_enabled_sources(
        self, *, source_types: Sequence[str] | None = None
    ) -> list[SourceRecord]:
        items = [src for src in self.sources.values() if src.is_enabled]
        if source_types is not None:
            allowed = set(source_types)
            items = [src for src in items if src.source_type in allowed]
        return items

    async def list_recent_fingerprints(
        self, *, since_utc: datetime, limit: int = 5000
    ) -> list[RecentArticleFingerprint]:
        items = [
            RecentArticleFingerprint(url_hash=art.url_hash, simhash=art.simhash)
            for art in self.articles.values()
            if art.fetched_at >= since_utc
        ]
        return items[:limit]

    @asynccontextmanager
    async def sync_execution_lock(
        self,
        *,
        trigger_type: SyncTriggerType,
        stale_after_seconds: float,
    ) -> AsyncIterator[SyncRunAcquisition]:
        now = datetime.now(UTC)
        stale_cutoff = now - timedelta(seconds=stale_after_seconds)

        if self._sync_lock_held:
            active = next((r for r in reversed(self.runs) if r.status == "running"), None)
            if active is not None:
                yield SyncRunAcquisition(run=active, acquired=False)
                return

        active_fresh: IngestionRunRecord | None = None
        updated_runs: list[IngestionRunRecord] = []
        for run in self.runs:
            if run.status == "running":
                if run.started_at >= stale_cutoff:
                    active_fresh = run
                    updated_runs.append(run)
                else:
                    updated_runs.append(
                        replace(
                            run,
                            status="failed",
                            error_summary="Recovered stale running sync.",
                            finished_at=now,
                        )
                    )
            else:
                updated_runs.append(run)
        self.runs = updated_runs

        if active_fresh is not None:
            yield SyncRunAcquisition(run=active_fresh, acquired=False)
            return

        self._sync_lock_held = True
        created = await self.create_ingestion_run(trigger_type=trigger_type)
        try:
            yield SyncRunAcquisition(run=created, acquired=True)
        finally:
            self._sync_lock_held = False

    async def create_ingestion_run(self, *, trigger_type: SyncTriggerType) -> IngestionRunRecord:
        run = IngestionRunRecord(
            id=uuid4(),
            trigger_type=trigger_type,
            status="running",
            fetched_count=0,
            deduplicated_count=0,
            curated_count=0,
            dropped_count=0,
            failed_count=0,
            error_summary=None,
            started_at=datetime.now(UTC),
            finished_at=None,
        )
        self.runs.append(run)
        return run

    async def update_ingestion_run_progress(
        self,
        run_id: UUID,
        *,
        fetched_count: int,
        deduplicated_count: int,
        curated_count: int,
        dropped_count: int,
        failed_count: int,
    ) -> IngestionRunRecord:
        current = next(r for r in self.runs if r.id == run_id)
        updated = replace(
            current,
            fetched_count=fetched_count,
            deduplicated_count=deduplicated_count,
            curated_count=curated_count,
            dropped_count=dropped_count,
            failed_count=failed_count,
        )
        self.runs = [updated if r.id == run_id else r for r in self.runs]
        return updated

    async def complete_ingestion_run(
        self,
        run_id: UUID,
        *,
        fetched_count: int,
        deduplicated_count: int,
        curated_count: int,
        dropped_count: int,
        failed_count: int,
    ) -> IngestionRunRecord:
        current = next(r for r in self.runs if r.id == run_id)
        updated = IngestionRunRecord(
            id=current.id,
            trigger_type=current.trigger_type,
            status="completed",
            fetched_count=fetched_count,
            deduplicated_count=deduplicated_count,
            curated_count=curated_count,
            dropped_count=dropped_count,
            failed_count=failed_count,
            error_summary=None,
            started_at=current.started_at,
            finished_at=datetime.now(UTC),
        )
        self.runs = [updated if r.id == run_id else r for r in self.runs]
        return updated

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
    ) -> IngestionRunRecord:
        current = next(r for r in self.runs if r.id == run_id)
        updated = IngestionRunRecord(
            id=current.id,
            trigger_type=current.trigger_type,
            status="failed",
            fetched_count=fetched_count,
            deduplicated_count=deduplicated_count,
            curated_count=curated_count,
            dropped_count=dropped_count,
            failed_count=failed_count,
            error_summary=error_summary,
            started_at=current.started_at,
            finished_at=datetime.now(UTC),
        )
        self.runs = [updated if r.id == run_id else r for r in self.runs]
        return updated

    async def insert_articles_and_mark_sources(
        self,
        *,
        articles: Sequence[NewArticleData],
        touched_source_ids: Sequence[UUID],
        fetched_at: datetime,
    ) -> PersistArticlesResult:
        existing_hashes = {art.url_hash for art in self.articles.values()}
        inserted: list[ArticleRecord] = []
        merged_count = 0
        for item in articles:
            if item.embedding is not None:
                best_id: UUID | None = None
                best_sim = -1.0
                for art_id, art_vec in self.embeddings.items():
                    art = self.articles[art_id]
                    sim = cosine_similarity(item.embedding, art_vec)
                    if (
                        is_semantic_duplicate(
                            sim,
                            candidate_fetched_at=item.fetched_at,
                            existing_published_at=art.published_at,
                        )
                        and sim > best_sim
                    ):
                        best_sim = sim
                        best_id = art_id
                if best_id is not None:
                    primary = self.articles[best_id]
                    known_urls = {primary.canonical_url}
                    known_urls.update(
                        entry.get("canonical_url", "") for entry in primary.related_sources_json
                    )
                    if item.canonical_url not in known_urls:
                        sibling_entry = {
                            "source_name": item.source_name,
                            "source_type": item.source_type,
                            "canonical_url": item.canonical_url,
                            "title": item.title,
                        }
                        updated = replace(
                            primary,
                            signal_heat_count=primary.signal_heat_count + 1,
                            related_sources_json=(
                                *primary.related_sources_json,
                                sibling_entry,
                            ),
                        )
                        self.articles[best_id] = updated
                        inserted = [updated if rec.id == best_id else rec for rec in inserted]
                        merged_count += 1
                    continue

            if item.url_hash in existing_hashes:
                continue
            existing_hashes.add(item.url_hash)
            record = ArticleRecord(
                id=uuid4(),
                source_id=item.source_id,
                source_type=item.source_type,
                source_name=item.source_name,
                canonical_url=item.canonical_url,
                url_hash=item.url_hash,
                simhash=item.simhash,
                title=item.title,
                raw_content=item.raw_content,
                summary=item.summary,
                long_summary=item.long_summary,
                tags=item.tags,
                importance_score=item.importance_score,
                signal_heat_count=1,
                related_sources_json=(),
                metadata_json=item.metadata_json,
                published_at=item.published_at,
                fetched_at=item.fetched_at,
            )
            self.articles[record.id] = record
            if item.embedding is not None:
                self.embeddings[record.id] = item.embedding
            inserted.append(record)

        for src_id in touched_source_ids:
            if src_id in self.sources:
                src = self.sources[src_id]
                self.sources[src_id] = SourceRecord(
                    id=src.id,
                    name=src.name,
                    source_type=src.source_type,
                    url=src.url,
                    category=src.category,
                    is_enabled=src.is_enabled,
                    config_json=src.config_json,
                    last_fetched_at=fetched_at,
                )
        return PersistArticlesResult(inserted=inserted, merged_count=merged_count)

    async def get_latest_ingestion_run(self) -> IngestionRunRecord | None:
        return self.runs[-1] if self.runs else None

    async def purge_expired_articles(self, *, cutoff_utc: datetime) -> int:
        cutoff = (
            cutoff_utc.replace(tzinfo=UTC)
            if cutoff_utc.tzinfo is None
            else cutoff_utc.astimezone(UTC)
        )
        expired_ids = [
            art_id
            for art_id, art in self.articles.items()
            if (
                art.fetched_at.replace(tzinfo=UTC)
                if art.fetched_at.tzinfo is None
                else art.fetched_at.astimezone(UTC)
            )
            < cutoff
        ]
        for art_id in expired_ids:
            self.articles.pop(art_id, None)
            self.embeddings.pop(art_id, None)
        return len(expired_ids)

    async def list_brief_dates(self, *, tz_name: str, limit: int = 30) -> list[BriefDateCount]:
        owner_tz = ZoneInfo(tz_name)
        counts: dict[date, int] = {}
        for art in self.articles.values():
            pub = (
                art.published_at.replace(tzinfo=UTC)
                if art.published_at.tzinfo is None
                else art.published_at
            )
            day = pub.astimezone(owner_tz).date()
            counts[day] = counts.get(day, 0) + 1
        ordered = sorted(counts.items(), key=lambda item: item[0], reverse=True)
        return [BriefDateCount(brief_date=day, count=cnt) for day, cnt in ordered[:limit]]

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
    ) -> tuple[list[ArticleRecord], int]:
        needle = query.strip().lower() if query else ""
        normalized_tag = tag.strip().lower() if tag else ""

        matching: list[ArticleRecord] = []
        for art in self.articles.values():
            if not (start_utc <= art.published_at < end_utc):
                continue
            if source_type and art.source_type != source_type:
                continue
            if source_id is not None and art.source_id != source_id:
                continue
            if category:
                src = self.sources.get(art.source_id) if art.source_id is not None else None
                art_cat = src.category if src is not None else "Other"
                if art_cat != category:
                    continue
            if normalized_tag and not any(t.lower() == normalized_tag for t in art.tags):
                continue
            if needle:
                haystack_hit = (
                    needle in art.title.lower()
                    or needle in art.summary.lower()
                    or needle in art.source_name.lower()
                    or needle in " ".join(art.tags).lower()
                )
                if not haystack_hit:
                    continue
            matching.append(art)
        matching.sort(
            key=lambda a: (a.importance_score, a.signal_heat_count, a.published_at),
            reverse=True,
        )
        return matching[offset : offset + limit], len(matching)

    async def get_brief_facets(self, *, start_utc: datetime, end_utc: datetime) -> BriefFacets:
        categories: set[str] = set()
        source_types: set[str] = set()
        sources_by_id: dict[UUID, BriefSourceFacet] = {}
        tags: set[str] = set()

        for art in self.articles.values():
            if not (start_utc <= art.published_at < end_utc):
                continue
            src = self.sources.get(art.source_id) if art.source_id is not None else None
            cat = src.category if src is not None else "Other"
            categories.add(cat)
            source_types.add(art.source_type)
            if art.source_id is not None:
                sources_by_id[art.source_id] = BriefSourceFacet(
                    id=art.source_id,
                    name=art.source_name,
                    source_type=art.source_type,
                    category=cat,
                )
            for t in art.tags:
                if t.strip():
                    tags.add(t)

        return BriefFacets(
            categories=tuple(sorted(categories)),
            source_types=tuple(sorted(source_types)),
            sources=tuple(sorted(sources_by_id.values(), key=lambda s: s.name.lower())),
            tags=tuple(sorted(tags)),
        )

    async def get_article_by_id(self, article_id: UUID) -> ArticleRecord | None:
        return self.articles.get(article_id)

    async def search_articles(self, *, query: str, limit: int) -> list[ArticleRecord]:
        needle = query.strip().lower()
        matching = [
            art
            for art in self.articles.values()
            if needle in art.title.lower()
            or needle in art.summary.lower()
            or any(needle in tag.lower() for tag in art.tags)
        ]
        matching.sort(
            key=lambda a: (a.importance_score, a.signal_heat_count, a.published_at),
            reverse=True,
        )
        return matching[:limit]

    async def list_trending_repos(self, *, limit: int) -> list[ArticleRecord]:
        repos = [a for a in self.articles.values() if a.source_type == "github_trending"]
        repos.sort(
            key=lambda a: (a.importance_score, a.signal_heat_count, a.published_at),
            reverse=True,
        )
        return repos[:limit]

    async def list_scraper_credentials(self, *, owner_id: UUID) -> list[StoredScraperCredential]:
        items = [
            cred
            for (cred_owner_id, _), cred in self.scraper_credentials.items()
            if cred_owner_id == owner_id
        ]
        return sorted(items, key=lambda item: item.provider)

    async def get_scraper_credential(
        self, *, owner_id: UUID, provider: ScraperProvider
    ) -> StoredScraperCredential | None:
        return self.scraper_credentials.get((owner_id, provider))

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
    ) -> StoredScraperCredential:
        now = datetime.now(UTC)
        existing = self.scraper_credentials.get((owner_id, provider))
        cred = StoredScraperCredential(
            id=existing.id if existing is not None else uuid4(),
            owner_id=owner_id,
            provider=provider,
            encrypted_payload=encrypted_payload,
            cookie_count=cookie_count,
            status=status,
            status_detail=status_detail,
            last_verified_at=last_verified_at,
            updated_at=now,
        )
        self.scraper_credentials[(owner_id, provider)] = cred
        return cred

    async def update_scraper_credential_status(
        self,
        *,
        owner_id: UUID,
        provider: ScraperProvider,
        status: str,
        status_detail: str | None,
        last_verified_at: datetime | None = None,
    ) -> None:
        existing = self.scraper_credentials.get((owner_id, provider))
        if existing is None:
            return
        self.scraper_credentials[(owner_id, provider)] = replace(
            existing,
            status=status,
            status_detail=status_detail,
            last_verified_at=(
                last_verified_at if last_verified_at is not None else existing.last_verified_at
            ),
            updated_at=datetime.now(UTC),
        )

    async def delete_scraper_credential(self, *, owner_id: UUID, provider: ScraperProvider) -> bool:
        return self.scraper_credentials.pop((owner_id, provider), None) is not None


class InMemoryEmailRepository:
    """In-memory fake at the EmailRepository port preserving owner_id scoping."""

    def __init__(self) -> None:
        self.connections: dict[UUID, EmailConnectionRecord] = {}
        self.emails: dict[UUID, EmailSummaryRecord] = {}
        self.classifications: dict[UUID, TriageResult] = {}
        self.corrected_trays: dict[UUID, TrayName] = {}
        self.feedback_events: list[dict[str, object]] = []
        self.triage_states: dict[UUID, EmailTriageStateRecord] = {}
        self.sync_runs: list[EmailSyncRunRecord] = []
        self.sync_run_ids: dict[UUID, list[UUID]] = {}
        self._sync_locks_held: set[UUID] = set()
        self.action_audits: list[EmailActionAuditRecord] = []

    async def get_connection(self, *, owner_id: UUID) -> EmailConnectionRecord | None:
        return self.connections.get(owner_id)

    async def upsert_connection(
        self,
        *,
        owner_id: UUID,
        gmail_address: str | None,
        status: ConnectionStatus,
        encrypted_tokens: str | None,
        scopes: str | None,
        last_error: str | None,
    ) -> EmailConnectionRecord:
        now = datetime.now(UTC)
        existing = self.connections.get(owner_id)
        record = EmailConnectionRecord(
            id=existing.id if existing is not None else uuid4(),
            owner_id=owner_id,
            gmail_address=gmail_address,
            status=status,
            encrypted_tokens=encrypted_tokens,
            scopes=scopes,
            last_history_id=existing.last_history_id if existing is not None else None,
            last_synced_at=existing.last_synced_at if existing is not None else None,
            last_error=last_error,
            created_at=existing.created_at if existing is not None else now,
            updated_at=now,
        )
        self.connections[owner_id] = record
        return record

    async def update_connection_status(
        self,
        *,
        owner_id: UUID,
        status: ConnectionStatus,
        last_error: str | None = None,
        encrypted_tokens: str | None = None,
        update_tokens: bool = False,
    ) -> EmailConnectionRecord | None:
        existing = self.connections.get(owner_id)
        if existing is None:
            return None
        updated = replace(
            existing,
            status=status,
            last_error=last_error,
            encrypted_tokens=encrypted_tokens if update_tokens else existing.encrypted_tokens,
            updated_at=datetime.now(UTC),
        )
        self.connections[owner_id] = updated
        return updated

    async def update_connection_sync_checkpoint(
        self,
        *,
        owner_id: UUID,
        last_history_id: str | None,
        last_synced_at: datetime,
        gmail_address: str | None = None,
    ) -> EmailConnectionRecord | None:
        existing = self.connections.get(owner_id)
        if existing is None:
            return None
        updated = replace(
            existing,
            last_history_id=(
                last_history_id if last_history_id is not None else existing.last_history_id
            ),
            last_synced_at=last_synced_at,
            gmail_address=(
                gmail_address
                if gmail_address and not existing.gmail_address
                else existing.gmail_address
            ),
            last_error=None,
            updated_at=datetime.now(UTC),
        )
        self.connections[owner_id] = updated
        return updated

    async def disconnect_connection(
        self,
        *,
        owner_id: UUID,
        purge_data: bool,
    ) -> EmailConnectionRecord | None:
        if purge_data:
            to_remove = [eid for eid, item in self.emails.items() if item.owner_id == owner_id]
            for eid in to_remove:
                self.emails.pop(eid, None)
                self.classifications.pop(eid, None)
                self.corrected_trays.pop(eid, None)
            self.feedback_events = [
                ev for ev in self.feedback_events if ev.get("owner_id") != owner_id
            ]
            self.triage_states.pop(owner_id, None)
            self.sync_runs = [r for r in self.sync_runs if r.owner_id != owner_id]
            self.sync_run_ids.pop(owner_id, None)

        existing = self.connections.get(owner_id)
        if existing is None:
            return None
        updated = replace(
            existing,
            status="disconnected",
            encrypted_tokens=None,
            last_error=None,
            gmail_address=None if purge_data else existing.gmail_address,
            scopes=None if purge_data else existing.scopes,
            last_history_id=None if purge_data else existing.last_history_id,
            last_synced_at=None if purge_data else existing.last_synced_at,
            updated_at=datetime.now(UTC),
        )
        self.connections[owner_id] = updated
        return updated

    @asynccontextmanager
    async def sync_execution_lock(
        self,
        *,
        owner_id: UUID,
        trigger_type: EmailSyncTriggerType,
        stale_after_seconds: float,
    ) -> AsyncIterator[EmailSyncAcquisition]:
        now = datetime.now(UTC)
        stale_cutoff = now - timedelta(seconds=stale_after_seconds)

        if owner_id in self._sync_locks_held:
            active = next(
                (
                    r
                    for r in reversed(self.sync_runs)
                    if r.owner_id == owner_id and r.status == "running"
                ),
                None,
            )
            if active is not None:
                yield EmailSyncAcquisition(run=active, acquired=False)
                return

        active_fresh: EmailSyncRunRecord | None = None
        updated_runs: list[EmailSyncRunRecord] = []
        for run in self.sync_runs:
            if run.owner_id == owner_id and run.status == "running":
                if run.started_at >= stale_cutoff:
                    active_fresh = run
                    updated_runs.append(run)
                else:
                    updated_runs.append(
                        replace(
                            run,
                            status="failed",
                            phase="done",
                            error_summary="Recovered stale running email sync.",
                            finished_at=now,
                        )
                    )
            else:
                updated_runs.append(run)
        self.sync_runs = updated_runs

        if active_fresh is not None:
            yield EmailSyncAcquisition(run=active_fresh, acquired=False)
            return

        self._sync_locks_held.add(owner_id)
        created = EmailSyncRunRecord(
            id=uuid4(),
            owner_id=owner_id,
            trigger_type=trigger_type,
            status="running",
            phase="listing",
            fetched_count=0,
            total_count=0,
            started_at=now,
            finished_at=None,
            error_summary=None,
        )
        self.sync_runs.append(created)
        self.sync_run_ids.setdefault(owner_id, []).append(created.id)
        try:
            yield EmailSyncAcquisition(run=created, acquired=True)
        finally:
            self._sync_locks_held.discard(owner_id)

    async def update_sync_run_progress(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        phase: EmailSyncPhase,
        fetched_count: int,
        total_count: int,
    ) -> EmailSyncRunRecord:
        current = next(r for r in self.sync_runs if r.id == run_id and r.owner_id == owner_id)
        updated = replace(
            current,
            phase=phase,
            fetched_count=fetched_count,
            total_count=total_count,
        )
        self.sync_runs = [updated if r.id == run_id else r for r in self.sync_runs]
        return updated

    async def complete_sync_run(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        fetched_count: int,
        total_count: int,
    ) -> EmailSyncRunRecord:
        current = next(r for r in self.sync_runs if r.id == run_id and r.owner_id == owner_id)
        updated = replace(
            current,
            status="completed",
            phase="done",
            fetched_count=fetched_count,
            total_count=total_count,
            finished_at=datetime.now(UTC),
            error_summary=None,
        )
        self.sync_runs = [updated if r.id == run_id else r for r in self.sync_runs]
        return updated

    async def fail_sync_run(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        error_summary: str,
        fetched_count: int,
        total_count: int,
    ) -> EmailSyncRunRecord:
        current = next(r for r in self.sync_runs if r.id == run_id and r.owner_id == owner_id)
        updated = replace(
            current,
            status="failed",
            phase="done",
            fetched_count=fetched_count,
            total_count=total_count,
            finished_at=datetime.now(UTC),
            error_summary=error_summary[:500],
        )
        self.sync_runs = [updated if r.id == run_id else r for r in self.sync_runs]
        return updated

    async def get_latest_sync_run(self, *, owner_id: UUID) -> EmailSyncRunRecord | None:
        owner_runs = [r for r in self.sync_runs if r.owner_id == owner_id]
        return owner_runs[-1] if owner_runs else None

    async def get_oldest_received_at(self, *, owner_id: UUID) -> datetime | None:
        owner_dates = [e.received_at for e in self.emails.values() if e.owner_id == owner_id]
        return min(owner_dates) if owner_dates else None

    async def upsert_emails(
        self,
        *,
        owner_id: UUID,
        emails: Sequence[UpsertEmailData],
    ) -> int:
        if not emails:
            return 0
        existing_by_msg_id = {
            e.gmail_message_id: eid for eid, e in self.emails.items() if e.owner_id == owner_id
        }
        for item in emails:
            existing_id = existing_by_msg_id.get(item.gmail_message_id)
            if existing_id is not None:
                prev = self.emails[existing_id]
                self.emails[existing_id] = replace(
                    prev,
                    thread_id=item.thread_id,
                    from_name=item.from_name,
                    from_email=item.from_email,
                    from_domain=item.from_domain,
                    subject=item.subject,
                    snippet=item.snippet,
                    body_clean=item.body_clean,
                    received_at=item.received_at,
                    has_unsubscribe=item.has_unsubscribe,
                    is_reply_to_me=item.is_reply_to_me,
                    gmail_is_unread=item.gmail_is_unread,
                    synced_at=item.synced_at,
                )
            else:
                new_id = uuid4()
                self.emails[new_id] = EmailSummaryRecord(
                    id=new_id,
                    owner_id=owner_id,
                    gmail_message_id=item.gmail_message_id,
                    thread_id=item.thread_id,
                    from_name=item.from_name,
                    from_email=item.from_email,
                    from_domain=item.from_domain,
                    subject=item.subject,
                    snippet=item.snippet,
                    body_clean=item.body_clean,
                    received_at=item.received_at,
                    is_read=False,
                    tray=None,
                    topic=None,
                    urgency=None,
                    is_handled=False,
                    has_unsubscribe=item.has_unsubscribe,
                    is_reply_to_me=item.is_reply_to_me,
                    gmail_is_unread=item.gmail_is_unread,
                    synced_at=item.synced_at,
                )
                existing_by_msg_id[item.gmail_message_id] = new_id
        return len(emails)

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
    ) -> tuple[list[EmailSummaryRecord], int]:
        needle = query.strip().lower() if query else ""
        matches: list[EmailSummaryRecord] = []
        for item in self.emails.values():
            if item.owner_id != owner_id:
                continue
            if handled_only and not item.is_handled:
                continue
            if not handled_only and not include_handled and item.is_handled:
                continue
            if tray == "pending" and item.tray is not None:
                continue
            if tray in TRAYS and item.tray != tray:
                continue
            if topic is not None and item.topic != topic:
                continue
            if needle and not (
                needle in item.subject.lower()
                or needle in item.from_name.lower()
                or needle in item.from_email.lower()
                or needle in item.snippet.lower()
                or needle in item.body_clean.lower()
            ):
                continue
            matches.append(item)

        if tray == "needs_reply":
            matches.sort(
                key=lambda item: (
                    1 if (item.urgency or 0) >= 4 else 0,
                    item.urgency or 0,
                    item.received_at,
                ),
                reverse=True,
            )
        else:
            matches.sort(key=lambda item: item.received_at, reverse=True)
        bounded_limit = max(1, min(limit, 100))
        bounded_offset = max(0, offset)
        return matches[bounded_offset : bounded_offset + bounded_limit], len(matches)

    async def set_email_read(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
        is_read: bool,
    ) -> EmailSummaryRecord | None:
        existing = self.emails.get(email_id)
        if existing is None or existing.owner_id != owner_id:
            return None
        updated = replace(existing, is_read=is_read)
        self.emails[email_id] = updated
        return updated

    async def add_email_feedback(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
        kind: FeedbackKind,
        value: str | None,
        created_at: datetime,
    ) -> EmailSummaryRecord | None:
        existing = self.emails.get(email_id)
        if existing is None or existing.owner_id != owner_id:
            return None
        self.feedback_events.append(
            {
                "owner_id": owner_id,
                "email_id": email_id,
                "kind": kind,
                "value": value,
                "created_at": created_at,
            }
        )
        if kind == "corrected_tray" and value in TRAYS:
            corrected = cast(TrayName, value)
            self.corrected_trays[email_id] = corrected
            updated = replace(existing, tray=corrected, corrected_tray=corrected)
        elif kind == "handled":
            updated = replace(existing, is_handled=True)
        else:
            updated = replace(existing, is_handled=False)
        self.emails[email_id] = updated
        return updated

    async def mark_tray_handled(
        self,
        *,
        owner_id: UUID,
        tray: TrayName,
        created_at: datetime,
    ) -> tuple[UUID, ...]:
        affected: list[UUID] = []
        candidates = sorted(
            (
                item
                for item in self.emails.values()
                if item.owner_id == owner_id and not item.is_handled and item.tray == tray
            ),
            key=lambda item: item.received_at,
            reverse=True,
        )
        for item in candidates:
            self.feedback_events.append(
                {
                    "owner_id": owner_id,
                    "email_id": item.id,
                    "kind": "handled",
                    "value": None,
                    "created_at": created_at,
                }
            )
            self.emails[item.id] = replace(item, is_handled=True)
            affected.append(item.id)
        return tuple(affected)

    async def get_email_by_id(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
    ) -> EmailSummaryRecord | None:
        item = self.emails.get(email_id)
        if item is None or item.owner_id != owner_id:
            return None
        return item

    async def search_emails(
        self,
        *,
        owner_id: UUID,
        query: str,
        limit: int = 20,
    ) -> list[EmailSummaryRecord]:
        needle = query.strip().lower()
        matches = [
            item
            for item in self.emails.values()
            if item.owner_id == owner_id
            and (
                not needle
                or needle in item.subject.lower()
                or needle in item.from_name.lower()
                or needle in item.from_email.lower()
                or needle in item.snippet.lower()
                or needle in item.body_clean.lower()
            )
        ]
        matches.sort(key=lambda item: item.received_at, reverse=True)
        return matches[: max(1, min(limit, 100))]

    async def get_email_thread(
        self,
        *,
        owner_id: UUID,
        thread_id: str,
        limit: int = 500,
    ) -> list[EmailSummaryRecord]:
        bounded_limit = max(1, min(limit, 500))
        matches = [
            item
            for item in self.emails.values()
            if item.owner_id == owner_id and item.thread_id == thread_id
        ]
        matches.sort(key=lambda item: item.received_at)
        return matches[:bounded_limit]

    async def count_pending_triage_emails(self, *, owner_id: UUID) -> int:
        return sum(
            1
            for eid, item in self.emails.items()
            if item.owner_id == owner_id and eid not in self.classifications
        )

    async def list_unclassified_emails(
        self,
        *,
        owner_id: UUID,
        limit: int = 5,
    ) -> list[EmailSummaryRecord]:
        matches = [
            item
            for eid, item in self.emails.items()
            if item.owner_id == owner_id and eid not in self.classifications
        ]
        matches.sort(key=lambda item: item.received_at, reverse=True)
        return matches[: max(1, min(limit, 200))]

    async def save_email_classification(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
        result: TriageResult,
        classified_at: datetime,
    ) -> None:
        _ = classified_at
        existing = self.emails.get(email_id)
        if existing is None or existing.owner_id != owner_id:
            raise EmailNotFoundError("Requested email was not found.")
        self.classifications[email_id] = result
        corrected = self.corrected_trays.get(email_id)
        effective_tray = corrected if corrected is not None else result.tray
        self.emails[email_id] = replace(
            existing,
            tray=effective_tray,
            predicted_tray=result.tray,
            corrected_tray=corrected,
            topic=result.topic,
            urgency=result.urgency,
            is_personal=result.is_personal,
            low_confidence=result.low_confidence,
            is_calibrated=result.is_calibrated,
            tray_probs=dict(result.tray_probs),
            classification_model=result.model,
            classification_provider=result.provider,
        )

    async def get_triage_state(self, *, owner_id: UUID) -> EmailTriageStateRecord | None:
        return self.triage_states.get(owner_id)

    async def upsert_triage_state(
        self,
        *,
        state: EmailTriageStateRecord,
    ) -> EmailTriageStateRecord:
        self.triage_states[state.owner_id] = state
        return state

    async def reset_triage(self, *, owner_id: UUID) -> EmailTriageResetRecord:
        now = datetime.now(UTC)
        owner_email_ids = [eid for eid, item in self.emails.items() if item.owner_id == owner_id]
        cleared_classifications = 0
        for eid in owner_email_ids:
            if self.classifications.pop(eid, None) is not None:
                cleared_classifications += 1
            self.corrected_trays.pop(eid, None)
            self.emails[eid] = replace(
                self.emails[eid],
                tray=None,
                predicted_tray=None,
                corrected_tray=None,
                topic=None,
                urgency=None,
                is_personal=None,
                low_confidence=False,
                is_calibrated=None,
                tray_probs=None,
                classification_model=None,
                classification_provider=None,
            )

        remaining_events: list[dict[str, object]] = []
        cleared_corrections = 0
        for ev in self.feedback_events:
            if ev.get("owner_id") == owner_id and ev.get("kind") == "corrected_tray":
                cleared_corrections += 1
            else:
                remaining_events.append(ev)
        self.feedback_events = remaining_events

        reset_state = EmailTriageStateRecord(
            owner_id=owner_id,
            active=False,
            rate_limited=False,
            next_retry_at=None,
            last_tick_at=None,
            run_started_at=None,
            run_finished_at=None,
            run_classified=0,
            run_failed=0,
            run_total=0,
            run_input_tokens=0,
            last_error=None,
            updated_at=now,
        )
        self.triage_states[owner_id] = reset_state
        return EmailTriageResetRecord(
            cleared_classifications=cleared_classifications,
            cleared_corrections=cleared_corrections,
            pending_emails=len(owner_email_ids),
            triage=reset_state,
        )

    async def get_email_stats(self, *, owner_id: UUID) -> EmailStatsRecord:
        tray_counts: dict[str, int] = {tray: 0 for tray in TRAYS}
        pending = 0
        done = 0
        classified = 0
        corrected = 0
        jev_tokens = 0
        llm_tokens = 0

        for eid, item in self.emails.items():
            if item.owner_id != owner_id:
                continue
            cls = self.classifications.get(eid)
            corrected_tray = self.corrected_trays.get(eid)
            if cls is None:
                pending += 1
                effective_tray = corrected_tray or item.tray
            else:
                classified += 1
                if corrected_tray is not None and corrected_tray != cls.tray:
                    corrected += 1
                tokens = int(cls.input_tokens or 0)
                if cls.provider == "llm":
                    llm_tokens += tokens
                else:
                    jev_tokens += tokens
                effective_tray = corrected_tray or cls.tray

            if item.is_handled:
                done += 1
            elif effective_tray in tray_counts:
                tray_counts[effective_tray] += 1

        now = datetime.now(UTC)
        triage_state = self.triage_states.get(
            owner_id,
            EmailTriageStateRecord(
                owner_id=owner_id,
                active=False,
                rate_limited=False,
                next_retry_at=None,
                last_tick_at=None,
                run_started_at=None,
                run_finished_at=None,
                run_classified=0,
                run_failed=0,
                run_total=0,
                run_input_tokens=0,
                last_error=None,
                updated_at=now,
            ),
        )
        return EmailStatsRecord(
            needs_reply=tray_counts["needs_reply"],
            updates=tray_counts["updates"],
            promotional=tray_counts["promotional"],
            sales=tray_counts["sales"],
            spam=tray_counts["spam"],
            pending=pending,
            done=done,
            classified=classified,
            corrected=corrected,
            agreement=compute_agreement_ratio(classified=classified, corrected=corrected),
            estimated_usd=estimate_triage_cost_usd(
                jev_input_tokens=jev_tokens,
                llm_input_tokens=llm_tokens,
            ),
            total_input_tokens=jev_tokens + llm_tokens,
            latest_sync_run=await self.get_latest_sync_run(owner_id=owner_id),
            triage=triage_state,
        )

    async def get_email_by_gmail_message_id(
        self,
        *,
        owner_id: UUID,
        gmail_message_id: str,
    ) -> EmailSummaryRecord | None:
        for item in self.emails.values():
            if item.owner_id == owner_id and item.gmail_message_id == gmail_message_id:
                return item
        return None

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
    ) -> EmailActionAuditRecord:
        entry = EmailActionAuditRecord(
            id=uuid4(),
            owner_id=owner_id,
            action_type=action_type,
            target_email_id=target_email_id,
            gmail_message_id=gmail_message_id,
            gmail_draft_id=gmail_draft_id,
            thread_id=thread_id,
            approval_id=approval_id,
            status=status,
            safe_summary=dict(safe_summary or {}),
            trace_id=trace_id,
            created_at=created_at or datetime.now(UTC),
        )
        self.action_audits.append(entry)
        return entry

    async def list_action_audits(
        self,
        *,
        owner_id: UUID,
        limit: int = 50,
    ) -> list[EmailActionAuditRecord]:
        rows = [item for item in self.action_audits if item.owner_id == owner_id]
        rows.sort(key=lambda item: item.created_at, reverse=True)
        return rows[: max(1, min(limit, 100))]


class FakeEmailClassifier:
    """Deterministic fake at the EmailClassifier port for tests."""

    def __init__(self, *, is_configured: bool = True) -> None:
        self._is_configured = is_configured
        self.calls: list[str] = []

    @property
    def is_configured(self) -> bool:
        return self._is_configured

    async def classify(self, email: EmailTriageInput) -> TriageResult:
        self.calls.append(email.subject)
        subject_lower = email.subject.lower()
        if (
            "interview" in subject_lower
            or "deadline" in subject_lower
            or "checkpoint" in subject_lower
        ):
            return TriageResult(
                tray="needs_reply",
                tray_probs={
                    "needs_reply": 0.82,
                    "updates": 0.12,
                    "promotional": 0.03,
                    "sales": 0.02,
                    "spam": 0.01,
                },
                topic="school" if "checkpoint" in subject_lower else "career",
                urgency=5 if "interview" in subject_lower else 4,
                is_personal=0.9,
                low_confidence=False,
                is_calibrated=True,
                model="typesafe-ai/jev",
                provider="jev",
                input_tokens=300,
            )
        if email.has_unsubscribe or "digest" in subject_lower or "newsletter" in subject_lower:
            return TriageResult(
                tray="promotional",
                tray_probs={
                    "needs_reply": 0.04,
                    "updates": 0.14,
                    "promotional": 0.78,
                    "sales": 0.03,
                    "spam": 0.01,
                },
                topic="general",
                urgency=1,
                is_personal=0.05,
                low_confidence=False,
                is_calibrated=True,
                model="typesafe-ai/jev",
                provider="jev",
                input_tokens=250,
            )
        return TriageResult(
            tray="updates",
            tray_probs={
                "needs_reply": 0.10,
                "updates": 0.82,
                "promotional": 0.04,
                "sales": 0.03,
                "spam": 0.01,
            },
            topic="finance"
            if "statement" in subject_lower or "bank" in email.from_email.lower()
            else "general",
            urgency=2,
            is_personal=0.08,
            low_confidence=False,
            is_calibrated=True,
            model="typesafe-ai/jev",
            provider="jev",
            input_tokens=220,
        )


class FakeGmailOAuthClient:
    """Deterministic fake at the GmailOAuthClient port for OAuth, refresh, and revoke tests."""

    def __init__(
        self,
        *,
        gmail_address: str = "owner.inbox@gmail.com",
        granted_scope: str = GMAIL_READONLY_SCOPE,
        fail_refresh_invalid_grant: bool = False,
    ) -> None:
        self.gmail_address = gmail_address
        self.granted_scope = granted_scope
        self.fail_refresh_invalid_grant = fail_refresh_invalid_grant
        self.exchanged_codes: list[tuple[str, str, str]] = []
        self.refreshed_tokens: list[str] = []
        self.revoked_tokens: list[str] = []
        self.exchange_counter = 0

    async def exchange_code(
        self,
        *,
        code: str,
        code_verifier: str,
        redirect_uri: str,
        allow_write_scopes: bool = False,
    ) -> OAuthExchangeResult:
        self.exchanged_codes.append((code, code_verifier, redirect_uri))
        self.exchange_counter += 1
        if "https://mail.google.com/" in self.granted_scope:
            raise GmailOAuthScopeError("Full Gmail scope is forbidden.")
        if allow_write_scopes:
            effective_scope = (
                self.granted_scope
                if self.granted_scope != GMAIL_READONLY_SCOPE
                else " ".join(GMAIL_WRITE_SCOPES)
            )
            if "gmail.compose" not in effective_scope or "gmail.modify" not in effective_scope:
                raise GmailOAuthScopeError("Gmail write upgrade requires compose & modify scopes.")
        else:
            effective_scope = self.granted_scope
            if (
                "gmail.modify" in effective_scope
                or "gmail.compose" in effective_scope
                or GMAIL_READONLY_SCOPE not in effective_scope
            ):
                raise GmailOAuthScopeError("Gmail OAuth token must remain strictly read-only.")
        return OAuthExchangeResult(
            tokens=OAuthTokenBundle(
                access_token=f"ya29.fake-access-{self.exchange_counter}",
                refresh_token=f"1//fake-refresh-{self.exchange_counter}",
                expires_at_iso=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
                token_type="Bearer",
                scope=effective_scope,
            ),
            gmail_address=self.gmail_address,
        )

    async def refresh_access_token(self, *, refresh_token: str) -> OAuthRefreshResult:
        self.refreshed_tokens.append(refresh_token)
        if self.fail_refresh_invalid_grant:
            raise GmailInvalidGrantError(
                "Gmail authorization expired or was revoked. "
                "Reconnect Gmail to resume background sync."
            )
        return OAuthRefreshResult(
            access_token="ya29.refreshed-access-token",
            expires_at_iso=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            refresh_token=refresh_token,
            scope=self.granted_scope,
        )

    async def revoke_token(self, *, token: str) -> None:
        self.revoked_tokens.append(token)


class FakeGmailClient:
    """Deterministic stateful fake at the `GmailClient` port for read, write & HITL tests."""

    def __init__(self) -> None:
        self.profile = GmailProfile(email_address="owner.inbox@gmail.com", history_id="100")
        self.inbox_message_ids: list[str] = []
        self.older_message_ids: list[str] = []
        self.new_history_message_ids: list[str] = []
        self.new_history_id: str | None = "110"
        self.expire_history_404: bool = False
        self.messages: dict[str, dict[str, object]] = {}
        self.sent_thread_ids: set[str] = set()
        self.drafts: dict[str, GmailDraftRecord] = {}
        self.sent_messages: list[GmailSentMessageRecord] = []
        self.sent_by_idempotency_key: dict[str, GmailSentMessageRecord] = {}
        self.labels: dict[str, GmailLabelRecord] = {
            "INBOX": GmailLabelRecord(id="INBOX", name="INBOX", label_type="system"),
            "SENT": GmailLabelRecord(id="SENT", name="SENT", label_type="system"),
            "TRASH": GmailLabelRecord(id="TRASH", name="TRASH", label_type="system"),
        }
        self.message_labels: dict[str, set[str]] = {}
        self.trashed_message_ids: list[str] = []
        self.fail_next_send_timeout_after_delivery: bool = False
        self.fail_next_send_timeout_before_delivery: bool = False
        self._draft_counter = 0
        self._sent_counter = 0
        self._label_counter = 0

    async def get_profile(self, *, access_token: str) -> GmailProfile:
        _ = access_token
        return self.profile

    async def list_messages(
        self,
        *,
        access_token: str,
        query: str,
        max_results: int,
        page_token: str | None = None,
    ) -> GmailMessageListPage:
        _ = (access_token, page_token)
        if query.strip() == "in:sent":
            sent_ids = [item.gmail_message_id for item in reversed(self.sent_messages)]
            return GmailMessageListPage(
                message_ids=tuple(sent_ids[:max_results]),
                next_page_token=None,
            )
        source = (
            self.older_message_ids
            if query.startswith("in:inbox before:")
            else self.inbox_message_ids
        )
        return GmailMessageListPage(
            message_ids=tuple(source[:max_results]),
            next_page_token=None,
        )

    async def get_message(self, *, access_token: str, message_id: str) -> dict[str, object]:
        _ = access_token
        if message_id in self.messages:
            return self.messages[message_id]
        for sent in self.sent_messages:
            if sent.gmail_message_id == message_id:
                return {
                    "id": sent.gmail_message_id,
                    "threadId": sent.thread_id,
                    "labelIds": list(sent.label_ids),
                    "payload": {"headers": []},
                }
        return self.messages[message_id]

    async def list_sent_thread_ids(
        self,
        *,
        access_token: str,
        target_thread_ids: Collection[str] | None = None,
        thread_ids: Collection[str] | None = None,
    ) -> set[str]:
        _ = access_token
        raw_targets = target_thread_ids if target_thread_ids is not None else thread_ids
        if raw_targets is None:
            return set(self.sent_thread_ids)
        return self.sent_thread_ids.intersection(set(raw_targets))

    async def list_history(
        self,
        *,
        access_token: str,
        start_history_id: str,
        page_token: str | None = None,
    ) -> GmailHistoryPage:
        _ = (access_token, start_history_id, page_token)
        if self.expire_history_404:
            raise GmailHistoryExpiredError("History cursor expired.")
        return GmailHistoryPage(
            added_message_ids=tuple(self.new_history_message_ids),
            latest_history_id=self.new_history_id,
            next_page_token=None,
        )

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
    ) -> GmailDraftRecord:
        del access_token
        self._draft_counter += 1
        draft_id = f"draft-{self._draft_counter}"
        msg_id = f"draft-msg-{self._draft_counter}-v1"
        to_t = tuple(to_emails)
        cc_t = tuple(cc_emails)
        bcc_t = tuple(bcc_emails)
        version_token = compute_draft_version_token(
            draft_id=draft_id,
            message_id=msg_id,
            thread_id=thread_id,
            to_emails=to_t,
            cc_emails=cc_t,
            bcc_emails=bcc_t,
            subject=subject,
            body_text=body_text,
        )
        rec = GmailDraftRecord(
            draft_id=draft_id,
            message_id=msg_id,
            thread_id=thread_id,
            to_emails=to_t,
            cc_emails=cc_t,
            bcc_emails=bcc_t,
            subject=subject,
            body_text=body_text,
            version_token=version_token,
            updated_at=datetime.now(UTC),
        )
        self.drafts[draft_id] = rec
        return rec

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
    ) -> GmailDraftRecord:
        del access_token
        existing = self.drafts.get(draft_id)
        if existing is None:
            raise GmailDraftNotFoundError(f"Gmail Draft `{draft_id}` was not found.")
        self._draft_counter += 1
        msg_id = f"draft-msg-{draft_id}-v{self._draft_counter}"
        to_t = tuple(to_emails)
        cc_t = tuple(cc_emails)
        bcc_t = tuple(bcc_emails)
        resolved_thread = thread_id if thread_id is not None else existing.thread_id
        version_token = compute_draft_version_token(
            draft_id=draft_id,
            message_id=msg_id,
            thread_id=resolved_thread,
            to_emails=to_t,
            cc_emails=cc_t,
            bcc_emails=bcc_t,
            subject=subject,
            body_text=body_text,
        )
        updated = GmailDraftRecord(
            draft_id=draft_id,
            message_id=msg_id,
            thread_id=resolved_thread,
            to_emails=to_t,
            cc_emails=cc_t,
            bcc_emails=bcc_t,
            subject=subject,
            body_text=body_text,
            version_token=version_token,
            updated_at=datetime.now(UTC),
        )
        self.drafts[draft_id] = updated
        return updated

    async def get_draft(self, *, access_token: str, draft_id: str) -> GmailDraftRecord:
        del access_token
        existing = self.drafts.get(draft_id)
        if existing is None:
            raise GmailDraftNotFoundError(f"Gmail Draft `{draft_id}` was not found.")
        return existing

    async def list_drafts(
        self, *, access_token: str, max_results: int = 20
    ) -> list[GmailDraftRecord]:
        del access_token
        return list(self.drafts.values())[:max_results]

    async def send_draft(
        self,
        *,
        access_token: str,
        draft_id: str,
        idempotency_key: str,
    ) -> GmailSentMessageRecord:
        del access_token
        existing = self.drafts.get(draft_id)
        if existing is None:
            raise GmailDraftNotFoundError(f"Gmail Draft `{draft_id}` was not found.")
        if self.fail_next_send_timeout_before_delivery:
            self.fail_next_send_timeout_before_delivery = False
            raise GmailSendTimeoutError("Simulated timeout before Gmail accepted send.")
        self._sent_counter += 1
        sent = GmailSentMessageRecord(
            gmail_message_id=f"sent-{self._sent_counter}",
            thread_id=existing.thread_id or f"thread-sent-{self._sent_counter}",
            label_ids=("SENT",),
            reconciled=False,
        )
        del self.drafts[draft_id]
        self.sent_messages.append(sent)
        self.sent_by_idempotency_key[idempotency_key] = sent
        self.sent_thread_ids.add(sent.thread_id)
        if self.fail_next_send_timeout_after_delivery:
            self.fail_next_send_timeout_after_delivery = False
            raise GmailSendTimeoutError("Simulated timeout after Gmail accepted draft send.")
        return sent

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
    ) -> GmailSentMessageRecord:
        del access_token, to_emails, subject, body_text, cc_emails, bcc_emails
        if self.fail_next_send_timeout_before_delivery:
            self.fail_next_send_timeout_before_delivery = False
            raise GmailSendTimeoutError("Simulated timeout before Gmail accepted message.")
        self._sent_counter += 1
        sent = GmailSentMessageRecord(
            gmail_message_id=f"sent-{self._sent_counter}",
            thread_id=thread_id or f"thread-sent-{self._sent_counter}",
            label_ids=("SENT",),
            reconciled=False,
        )
        self.sent_messages.append(sent)
        self.sent_by_idempotency_key[idempotency_key] = sent
        self.sent_thread_ids.add(sent.thread_id)
        if self.fail_next_send_timeout_after_delivery:
            self.fail_next_send_timeout_after_delivery = False
            raise GmailSendTimeoutError("Simulated timeout after Gmail accepted message send.")
        return sent

    async def find_sent_message_by_marker(
        self,
        *,
        access_token: str,
        idempotency_key: str,
    ) -> GmailSentMessageRecord | None:
        del access_token
        found = self.sent_by_idempotency_key.get(idempotency_key)
        if found is None:
            return None
        return replace(found, reconciled=True)

    async def list_labels(self, *, access_token: str) -> list[GmailLabelRecord]:
        del access_token
        return list(self.labels.values())

    async def create_label(self, *, access_token: str, name: str) -> GmailLabelRecord:
        del access_token
        self._label_counter += 1
        rec = GmailLabelRecord(
            id=f"Label_{self._label_counter}",
            name=name.strip(),
            label_type="user",
        )
        self.labels[rec.id] = rec
        return rec

    async def modify_message_labels(
        self,
        *,
        access_token: str,
        gmail_message_id: str,
        add_label_ids: Sequence[str] = (),
        remove_label_ids: Sequence[str] = (),
    ) -> GmailMessageLabelsRecord:
        del access_token
        current = self.message_labels.setdefault(gmail_message_id, {"INBOX"})
        for lid in add_label_ids:
            if lid:
                current.add(lid)
        for lid in remove_label_ids:
            current.discard(lid)
        msg_obj = self.messages.get(gmail_message_id, {})
        thread_id = str(msg_obj.get("threadId")) if msg_obj.get("threadId") else None
        return GmailMessageLabelsRecord(
            gmail_message_id=gmail_message_id,
            thread_id=thread_id,
            label_ids=tuple(sorted(current)),
        )

    async def trash_message(
        self,
        *,
        access_token: str,
        gmail_message_id: str,
    ) -> GmailTrashedMessageRecord:
        del access_token
        current = self.message_labels.setdefault(gmail_message_id, {"INBOX"})
        current.discard("INBOX")
        current.add("TRASH")
        if gmail_message_id not in self.trashed_message_ids:
            self.trashed_message_ids.append(gmail_message_id)
        msg_obj = self.messages.get(gmail_message_id, {})
        thread_id = str(msg_obj.get("threadId")) if msg_obj.get("threadId") else None
        return GmailTrashedMessageRecord(
            gmail_message_id=gmail_message_id,
            thread_id=thread_id,
            label_ids=tuple(sorted(current)),
        )


class FakeJobSourceAdapter:
    """Deterministic fake at the `JobSourceAdapter` port for unit/API/E2E tests."""

    def __init__(
        self,
        *,
        board_name: str,
        candidates: Sequence[RawJobCandidate] = (),
        error: str | None = None,
        completed_ats_urls: Sequence[str] = (),
    ) -> None:
        self._board_name = board_name
        self.candidates = list(candidates)
        self.error = error
        self.completed_ats_urls = tuple(completed_ats_urls)
        self.calls: list[tuple[UUID, int]] = []

    @property
    def board_name(self) -> str:
        return self._board_name

    async def fetch(
        self,
        *,
        watch: JobWatchRecord,
        results_limit: int,
    ) -> BoardFetchResult:
        self.calls.append((watch.id, results_limit))
        if self.error is not None:
            return BoardFetchResult(
                board=self._board_name,
                candidates=(),
                board_scan_complete=False,
                error=self.error,
            )
        return BoardFetchResult(
            board=self._board_name,
            candidates=tuple(self.candidates[:results_limit]),
            board_scan_complete=bool(self.completed_ats_urls),
            completed_ats_urls=self.completed_ats_urls,
        )


class InMemoryJobRepository:
    """In-memory fake at the `JobsRepository` port preserving dedup, lock, and owner scope."""

    def __init__(self) -> None:
        self.watches: dict[UUID, JobWatchRecord] = {}
        self.postings: dict[UUID, JobPostingRecord] = {}
        self.sync_runs: list[JobSyncRunRecord] = []
        self._sync_locks_held: set[UUID] = set()

    async def list_watches(self, *, owner_id: UUID) -> list[JobWatchRecord]:
        items = [w for w in self.watches.values() if w.owner_id == owner_id]
        return sorted(items, key=lambda w: (w.created_at, w.name), reverse=True)

    async def get_watch(self, *, owner_id: UUID, watch_id: UUID) -> JobWatchRecord | None:
        watch = self.watches.get(watch_id)
        if watch is None or watch.owner_id != owner_id:
            return None
        return watch

    async def create_watch(self, *, owner_id: UUID, data: NewJobWatchData) -> JobWatchRecord:
        now = datetime.now(UTC)
        record = JobWatchRecord(
            id=uuid4(),
            owner_id=owner_id,
            name=data.name,
            keywords=tuple(data.keywords),
            location=data.location,
            country=data.country,
            include_remote=data.include_remote,
            enabled_boards=tuple(data.enabled_boards),
            ats_urls=tuple(data.ats_urls),
            results_per_board=data.results_per_board,
            max_age_days=data.max_age_days,
            is_enabled=data.is_enabled,
            last_scanned_at=None,
            created_at=now,
            updated_at=now,
        )
        self.watches[record.id] = record
        return record

    async def update_watch(
        self,
        *,
        owner_id: UUID,
        watch_id: UUID,
        data: UpdateJobWatchData,
    ) -> JobWatchRecord | None:
        existing = self.watches.get(watch_id)
        if existing is None or existing.owner_id != owner_id:
            return None
        next_location = (
            None
            if data.clear_location
            else (data.location if data.location is not None else existing.location)
        )
        updated = replace(
            existing,
            name=data.name if data.name is not None else existing.name,
            keywords=tuple(data.keywords) if data.keywords is not None else existing.keywords,
            location=next_location,
            country=data.country if data.country is not None else existing.country,
            include_remote=(
                data.include_remote if data.include_remote is not None else existing.include_remote
            ),
            enabled_boards=(
                tuple(data.enabled_boards)
                if data.enabled_boards is not None
                else existing.enabled_boards
            ),
            ats_urls=tuple(data.ats_urls) if data.ats_urls is not None else existing.ats_urls,
            results_per_board=(
                data.results_per_board
                if data.results_per_board is not None
                else existing.results_per_board
            ),
            max_age_days=(
                data.max_age_days if data.max_age_days is not None else existing.max_age_days
            ),
            is_enabled=data.is_enabled if data.is_enabled is not None else existing.is_enabled,
            updated_at=datetime.now(UTC),
        )
        self.watches[watch_id] = updated
        return updated

    async def delete_watch(self, *, owner_id: UUID, watch_id: UUID) -> bool:
        existing = self.watches.get(watch_id)
        if existing is None or existing.owner_id != owner_id:
            return False
        del self.watches[watch_id]
        return True

    async def mark_watch_scanned(
        self, *, owner_id: UUID, watch_id: UUID, scanned_at: datetime
    ) -> None:
        existing = self.watches.get(watch_id)
        if existing is not None and existing.owner_id == owner_id:
            self.watches[watch_id] = replace(
                existing,
                last_scanned_at=scanned_at,
                updated_at=scanned_at,
            )

    @asynccontextmanager
    async def sync_execution_lock(
        self,
        *,
        owner_id: UUID,
        trigger_type: JobSyncTriggerType,
        boards_total: int,
        stale_after_seconds: float,
    ) -> AsyncIterator[JobSyncAcquisition]:
        now = datetime.now(UTC)
        stale_cutoff = now - timedelta(seconds=stale_after_seconds)

        if owner_id in self._sync_locks_held:
            active = next(
                (
                    r
                    for r in reversed(self.sync_runs)
                    if r.owner_id == owner_id and r.status == "running"
                ),
                None,
            )
            if active is not None:
                yield JobSyncAcquisition(run=active, acquired=False)
                return

        active_fresh: JobSyncRunRecord | None = None
        updated_runs: list[JobSyncRunRecord] = []
        for run in self.sync_runs:
            if run.owner_id == owner_id and run.status == "running":
                if run.started_at >= stale_cutoff:
                    active_fresh = run
                    updated_runs.append(run)
                else:
                    updated_runs.append(
                        replace(
                            run,
                            status="failed",
                            error_summary="Recovered stale running job scan.",
                            finished_at=now,
                        )
                    )
            else:
                updated_runs.append(run)
        self.sync_runs = updated_runs

        if active_fresh is not None:
            yield JobSyncAcquisition(run=active_fresh, acquired=False)
            return

        self._sync_locks_held.add(owner_id)
        created = JobSyncRunRecord(
            id=uuid4(),
            owner_id=owner_id,
            trigger_type=trigger_type,
            status="running",
            boards_total=boards_total,
            boards_completed=0,
            fetched_count=0,
            inserted_count=0,
            updated_count=0,
            deduped_count=0,
            pruned_count=0,
            board_results_json={},
            started_at=now,
            finished_at=None,
            error_summary=None,
        )
        self.sync_runs.append(created)
        try:
            yield JobSyncAcquisition(run=created, acquired=True)
        finally:
            self._sync_locks_held.discard(owner_id)

    async def update_sync_run_progress(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        boards_total: int,
        boards_completed: int,
        fetched_count: int,
        inserted_count: int,
        updated_count: int,
        deduped_count: int,
        pruned_count: int,
        board_results_json: dict[str, object],
    ) -> JobSyncRunRecord:
        current = next(r for r in self.sync_runs if r.id == run_id and r.owner_id == owner_id)
        updated = replace(
            current,
            boards_total=boards_total,
            boards_completed=boards_completed,
            fetched_count=fetched_count,
            inserted_count=inserted_count,
            updated_count=updated_count,
            deduped_count=deduped_count,
            pruned_count=pruned_count,
            board_results_json=dict(board_results_json),
        )
        self.sync_runs = [updated if r.id == run_id else r for r in self.sync_runs]
        return updated

    async def complete_sync_run(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        status: str,
        boards_total: int,
        boards_completed: int,
        fetched_count: int,
        inserted_count: int,
        updated_count: int,
        deduped_count: int,
        pruned_count: int,
        board_results_json: dict[str, object],
        error_summary: str | None = None,
    ) -> JobSyncRunRecord:
        current = next(r for r in self.sync_runs if r.id == run_id and r.owner_id == owner_id)
        updated = replace(
            current,
            status=status,  # type: ignore[arg-type]
            boards_total=boards_total,
            boards_completed=boards_completed,
            fetched_count=fetched_count,
            inserted_count=inserted_count,
            updated_count=updated_count,
            deduped_count=deduped_count,
            pruned_count=pruned_count,
            board_results_json=dict(board_results_json),
            finished_at=datetime.now(UTC),
            error_summary=error_summary[:500] if error_summary else None,
        )
        self.sync_runs = [updated if r.id == run_id else r for r in self.sync_runs]
        return updated

    async def fail_sync_run(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        error_summary: str,
        boards_total: int,
        boards_completed: int,
        fetched_count: int,
        inserted_count: int,
        updated_count: int,
        deduped_count: int,
        pruned_count: int,
        board_results_json: dict[str, object],
    ) -> JobSyncRunRecord:
        current = next(r for r in self.sync_runs if r.id == run_id and r.owner_id == owner_id)
        updated = replace(
            current,
            status="failed",
            boards_total=boards_total,
            boards_completed=boards_completed,
            fetched_count=fetched_count,
            inserted_count=inserted_count,
            updated_count=updated_count,
            deduped_count=deduped_count,
            pruned_count=pruned_count,
            board_results_json=dict(board_results_json),
            finished_at=datetime.now(UTC),
            error_summary=error_summary[:500],
        )
        self.sync_runs = [updated if r.id == run_id else r for r in self.sync_runs]
        return updated

    async def get_latest_sync_run(self, *, owner_id: UUID) -> JobSyncRunRecord | None:
        owner_runs = [r for r in self.sync_runs if r.owner_id == owner_id]
        return owner_runs[-1] if owner_runs else None

    async def upsert_job_postings(
        self,
        *,
        owner_id: UUID,
        postings: Sequence[UpsertJobPostingData],
        dedup_window_days: int,
        max_age_days: int | None = None,
    ) -> PersistJobPostingsResult:
        now = datetime.now(UTC)
        dedup_cutoff = now - timedelta(days=max(1, dedup_window_days))
        inserted_count = 0
        updated_count = 0
        deduped_count = 0

        for item in postings:
            owner_items = [p for p in self.postings.values() if p.owner_id == owner_id]
            matched = next(
                (p for p in owner_items if p.canonical_url_hash == item.canonical_url_hash),
                None,
            )
            is_stage2 = False
            if matched is None:
                candidates = [
                    p
                    for p in owner_items
                    if p.dedup_fingerprint == item.dedup_fingerprint
                    and p.last_seen_at >= dedup_cutoff
                ]
                if candidates:
                    matched = max(candidates, key=lambda p: p.last_seen_at)
                    is_stage2 = True

            if matched is not None:
                use_incoming_ats = item.primary_board == "ats" and matched.primary_board != "ats"
                next_url_hash = matched.canonical_url_hash
                if use_incoming_ats and matched.canonical_url_hash != item.canonical_url_hash:
                    has_collision = any(
                        p.owner_id == owner_id
                        and p.id != matched.id
                        and p.canonical_url_hash == item.canonical_url_hash
                        for p in self.postings.values()
                    )
                    if not has_collision:
                        next_url_hash = item.canonical_url_hash
                merged_desc = (
                    item.description_clean
                    if len(item.description_clean) > len(matched.description_clean)
                    else matched.description_clean
                )
                next_posted_at = (
                    item.posted_at
                    if item.posted_at is not None
                    and (matched.posted_at is None or item.posted_at > matched.posted_at)
                    else matched.posted_at
                )
                next_expires_at = (
                    item.expires_at
                    if item.expires_at is not None
                    and (matched.expires_at is None or item.expires_at > matched.expires_at)
                    else matched.expires_at
                )
                age_anchor = next_posted_at or matched.first_seen_at
                expired_by_deadline = next_expires_at is not None and next_expires_at < now
                expired_by_age = (
                    next_expires_at is None
                    and max_age_days is not None
                    and age_anchor < now - timedelta(days=max(1, max_age_days))
                )
                next_is_expired = matched.is_expired and (expired_by_deadline or expired_by_age)
                self.postings[matched.id] = replace(
                    matched,
                    external_id=(
                        item.external_id
                        if use_incoming_ats and item.external_id is not None
                        else matched.external_id
                    ),
                    primary_board=item.primary_board if use_incoming_ats else matched.primary_board,
                    apply_url=item.apply_url if use_incoming_ats else matched.apply_url,
                    canonical_url_hash=next_url_hash,
                    description_clean=merged_desc,
                    source_tags=merge_unique_strings(matched.source_tags, item.source_tags),
                    labels=merge_unique_strings(matched.labels, item.labels),
                    skills=merge_unique_strings(matched.skills, item.skills),
                    seen_sources=merge_seen_sources(matched.seen_sources, item.seen_sources),
                    raw_metadata_json=(
                        {**matched.raw_metadata_json, **item.raw_metadata_json}
                        if use_incoming_ats
                        else {**item.raw_metadata_json, **matched.raw_metadata_json}
                    ),
                    salary_min=(
                        matched.salary_min if matched.salary_min is not None else item.salary_min
                    ),
                    salary_max=(
                        matched.salary_max if matched.salary_max is not None else item.salary_max
                    ),
                    salary_currency=(
                        matched.salary_currency
                        if matched.salary_currency is not None
                        else item.salary_currency
                    ),
                    salary_interval=(
                        matched.salary_interval
                        if matched.salary_interval is not None
                        else item.salary_interval
                    ),
                    salary_raw=(
                        matched.salary_raw if matched.salary_raw is not None else item.salary_raw
                    ),
                    posted_at=next_posted_at,
                    expires_at=next_expires_at,
                    is_expired=next_is_expired,
                    city=matched.city if matched.city is not None else item.city,
                    country=matched.country if matched.country is not None else item.country,
                    work_mode=(
                        item.work_mode if matched.work_mode == "unknown" else matched.work_mode
                    ),
                    role_category=(
                        item.role_category
                        if matched.role_category == "other"
                        else matched.role_category
                    ),
                    seniority=(
                        item.seniority if matched.seniority == "unknown" else matched.seniority
                    ),
                    employment_type=(
                        item.employment_type
                        if matched.employment_type == "unknown"
                        else matched.employment_type
                    ),
                    last_seen_at=max(matched.last_seen_at, item.fetched_at),
                    updated_at=now,
                )
                if is_stage2:
                    deduped_count += 1
                else:
                    updated_count += 1
                continue

            new_record = JobPostingRecord(
                id=uuid4(),
                owner_id=owner_id,
                primary_board=item.primary_board,
                external_id=item.external_id,
                apply_url=item.apply_url,
                canonical_url_hash=item.canonical_url_hash,
                dedup_fingerprint=item.dedup_fingerprint,
                title=item.title,
                company=item.company,
                company_normalized=item.company_normalized,
                location_raw=item.location_raw,
                country=item.country,
                city=item.city,
                role_category=item.role_category,
                work_mode=item.work_mode,
                seniority=item.seniority,
                employment_type=item.employment_type,
                salary_min=item.salary_min,
                salary_max=item.salary_max,
                salary_currency=item.salary_currency,
                salary_interval=item.salary_interval,
                salary_raw=item.salary_raw,
                source_tags=item.source_tags,
                labels=item.labels,
                skills=item.skills,
                description_clean=item.description_clean,
                seen_sources=item.seen_sources,
                raw_metadata_json=item.raw_metadata_json,
                status="new",
                is_expired=False,
                expires_at=item.expires_at,
                posted_at=item.posted_at,
                first_seen_at=item.fetched_at,
                last_seen_at=item.fetched_at,
                created_at=now,
                updated_at=now,
            )
            self.postings[new_record.id] = new_record
            inserted_count += 1

        return PersistJobPostingsResult(
            inserted_count=inserted_count,
            updated_count=updated_count,
            deduped_count=deduped_count,
        )

    async def list_job_postings(
        self,
        *,
        owner_id: UUID,
        filters: JobPostingFilters,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[JobPostingRecord], int]:
        needle = filters.query.strip().lower() if filters.query else ""
        matches: list[JobPostingRecord] = []
        for item in self.postings.values():
            if item.owner_id != owner_id:
                continue
            if not filters.include_expired and item.is_expired:
                continue
            if filters.status is not None and item.status != filters.status:
                continue
            if filters.role_category is not None and item.role_category != filters.role_category:
                continue
            if filters.work_mode is not None and item.work_mode != filters.work_mode:
                continue
            if filters.seniority is not None and item.seniority != filters.seniority:
                continue
            if filters.board is not None and not (
                item.primary_board == filters.board
                or any(src.get("board") == filters.board for src in item.seen_sources)
            ):
                continue
            if filters.label is not None and filters.label not in item.labels:
                continue
            if filters.skill is not None and filters.skill not in item.skills:
                continue
            if filters.salary_disclosed and item.salary_min is None and item.salary_max is None:
                continue
            if needle and not (
                needle in item.title.lower()
                or needle in item.company.lower()
                or needle in item.description_clean.lower()
                or needle in (item.location_raw or "").lower()
            ):
                continue
            matches.append(item)

        if filters.sort == "salary_desc":
            matches.sort(
                key=lambda p: (
                    p.salary_max if p.salary_max is not None else (p.salary_min or -1),
                    p.posted_at or p.last_seen_at,
                ),
                reverse=True,
            )
        else:
            matches.sort(
                key=lambda p: (p.posted_at or p.last_seen_at, p.last_seen_at),
                reverse=True,
            )

        bounded_limit = max(1, min(limit, 100))
        bounded_offset = max(0, offset)
        return matches[bounded_offset : bounded_offset + bounded_limit], len(matches)

    async def get_job_posting_facets(
        self,
        *,
        owner_id: UUID,
        status: JobPostingStatus | None = None,
        include_expired: bool = False,
    ) -> JobPostingFacets:
        role_counts: Counter[str] = Counter()
        work_mode_counts: Counter[str] = Counter()
        seniority_counts: Counter[str] = Counter()
        board_counts: Counter[str] = Counter()
        label_counts: Counter[str] = Counter()
        skill_counts: Counter[str] = Counter()

        for item in self.postings.values():
            if item.owner_id != owner_id:
                continue
            if not include_expired and item.is_expired:
                continue
            if status is not None and item.status != status:
                continue
            role_counts[item.role_category] += 1
            work_mode_counts[item.work_mode] += 1
            seniority_counts[item.seniority] += 1
            board_counts[item.primary_board] += 1
            for label in dict.fromkeys(item.labels):
                if label.strip():
                    label_counts[label] += 1
            for skill in dict.fromkeys(item.skills):
                if skill.strip():
                    skill_counts[skill] += 1

        def _sorted(
            counter: Counter[str], *, limit: int | None = None
        ) -> tuple[JobFacetCount, ...]:
            ordered = sorted(counter.items(), key=lambda pair: (-pair[1], pair[0]))
            if limit is not None:
                ordered = ordered[:limit]
            return tuple(JobFacetCount(value=k, count=v) for k, v in ordered)

        return JobPostingFacets(
            role_categories=_sorted(role_counts),
            work_modes=_sorted(work_mode_counts),
            seniorities=_sorted(seniority_counts),
            boards=_sorted(board_counts),
            top_labels=_sorted(label_counts, limit=25),
            top_skills=_sorted(skill_counts, limit=25),
        )

    async def get_job_posting(self, *, owner_id: UUID, posting_id: UUID) -> JobPostingRecord | None:
        item = self.postings.get(posting_id)
        if item is None or item.owner_id != owner_id:
            return None
        return item

    async def update_job_posting_status(
        self,
        *,
        owner_id: UUID,
        posting_id: UUID,
        status: JobPostingStatus,
    ) -> JobPostingRecord | None:
        existing = self.postings.get(posting_id)
        if existing is None or existing.owner_id != owner_id:
            return None
        updated = replace(existing, status=status, updated_at=datetime.now(UTC))
        self.postings[posting_id] = updated
        return updated

    async def prune_expired_postings(
        self,
        *,
        owner_id: UUID,
        now: datetime,
        max_age_days: int,
        completed_ats_urls: Sequence[str],
        seen_ats_url_hashes: Mapping[str, frozenset[str] | set[str]],
    ) -> PruneExpiredPostingsResult:
        age_cutoff = now - timedelta(days=max(1, max_age_days))
        normalized_completed = [
            normalize_ats_board_url(url) for url in completed_ats_urls if url and url.strip()
        ]
        normalized_seen: dict[str, set[str]] = {
            normalize_ats_board_url(board_url): set(hashes)
            for board_url, hashes in seen_ats_url_hashes.items()
            if board_url and board_url.strip()
        }

        to_delete: list[UUID] = []
        marked_expired_count = 0

        for posting_id, item in list(self.postings.items()):
            if item.owner_id != owner_id:
                continue
            age_anchor = item.posted_at or item.first_seen_at
            is_expired_by_deadline = item.expires_at is not None and item.expires_at < now
            is_expired_by_age = item.expires_at is None and age_anchor < age_cutoff
            is_missing_ats = is_missing_from_completed_ats(
                canonical_url_hash=item.canonical_url_hash,
                apply_url=item.apply_url,
                raw_metadata_json=item.raw_metadata_json,
                seen_sources=item.seen_sources,
                completed_ats_urls=normalized_completed,
                seen_ats_url_hashes=normalized_seen,
            )
            if not (is_expired_by_deadline or is_expired_by_age or is_missing_ats):
                continue

            if item.status in {"new", "ignored"}:
                to_delete.append(posting_id)
            elif item.status in {"saved", "applied"} and not item.is_expired:
                self.postings[posting_id] = replace(item, is_expired=True, updated_at=now)
                marked_expired_count += 1

        for posting_id in to_delete:
            del self.postings[posting_id]

        return PruneExpiredPostingsResult(
            deleted_count=len(to_delete),
            marked_expired_count=marked_expired_count,
        )

    async def delete_job_posting(self, *, owner_id: UUID, posting_id: UUID) -> bool:
        existing = self.postings.get(posting_id)
        if existing is None or existing.owner_id != owner_id:
            return False
        del self.postings[posting_id]
        return True
