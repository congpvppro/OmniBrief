"""Shared pytest helpers and in-memory boundary fakes for OmniBrief backend tests."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from pydantic import SecretStr

from app.core.config import EmbeddingSettings, LlmSettings, Settings
from app.infrastructure.database.session import DatabaseHealthStatus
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
