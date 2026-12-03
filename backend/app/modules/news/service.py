"""Application service owning `news` orchestration, Stage 1 dedup, and Daily Brief queries."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.actor import ActorContext
from app.core.config import LlmSettings, Settings
from app.core.errors import LlmNotConfiguredError, LlmUpstreamError
from app.core.logging import log_event
from app.modules.news.domain import (
    DEFAULT_AI_RSS_SOURCES,
    hamming_distance,
    is_within_freshness_window,
    sanitize_article_body,
)
from app.modules.news.errors import ArticleNotFoundError, InvalidTimezoneError
from app.modules.news.ports import (
    ArticleCurator,
    ArticleRecord,
    BriefDateCount,
    BriefFacets,
    CurationInput,
    FetchedCandidate,
    IngestionRunRecord,
    NewArticleData,
    NewsRepository,
    SourceFetcher,
    SyncTriggerType,
)

logger = logging.getLogger("omnibrief.news.service")
_IANA_TZ_PATTERN = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")


def resolve_timezone(tz_name: str | None, *, default_tz: str) -> tuple[str, ZoneInfo]:
    """Validate an optional IANA timezone name against `ZoneInfo`, falling back to default."""
    if tz_name is None:
        return default_tz, ZoneInfo(default_tz)
    candidate = tz_name.strip()
    if not candidate or len(candidate) > 64 or not _IANA_TZ_PATTERN.match(candidate):
        raise InvalidTimezoneError("Timezone must be a valid IANA timezone identifier.")
    try:
        return candidate, ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidTimezoneError(f"Unknown IANA timezone: {candidate}") from exc


class NewsService:
    """Authoritative business boundary for AI News ingestion, curation, and retrieval."""

    def __init__(
        self,
        *,
        repository: NewsRepository,
        fetchers: Mapping[str, SourceFetcher],
        curator: ArticleCurator,
        settings: Settings,
        llm_settings: LlmSettings,
    ) -> None:
        self._repository = repository
        self._fetchers = dict(fetchers)
        self._curator = curator
        self._settings = settings
        self._llm_settings = llm_settings

    async def seed_default_sources(self) -> int:
        """Populate pre-selected curated AI RSS sources idempotently."""
        return await self._repository.seed_default_sources(DEFAULT_AI_RSS_SOURCES)

    async def sync_sources(
        self,
        *,
        actor: ActorContext,
        trigger_type: SyncTriggerType = "manual",
    ) -> IngestionRunRecord:
        """Fetch enabled Sources, apply Stage 1 dedup before LLM, curate, and persist Articles."""
        run = await self._repository.create_ingestion_run(trigger_type=trigger_type)
        now = datetime.now(UTC)

        fetched_count = 0
        deduplicated_count = 0
        dropped_count = 0
        failed_count = 0
        curated_count = 0

        try:
            async with asyncio.timeout(self._settings.news_sync_timeout_seconds):
                enabled_types = list(self._fetchers.keys())
                sources = await self._repository.list_enabled_sources(source_types=enabled_types)
                raw_candidates: list[FetchedCandidate] = []
                touched_source_ids: list[UUID] = []

                for source in sources:
                    fetcher = self._fetchers.get(source.source_type)
                    if fetcher is None:
                        continue
                    try:
                        items = await fetcher.fetch(
                            source,
                            max_candidates=self._settings.news_max_candidates_per_source,
                        )
                        raw_candidates.extend(items)
                        touched_source_ids.append(source.id)
                    except Exception as exc:
                        failed_count += 1
                        log_event(
                            logger,
                            logging.WARNING,
                            "news_source_fetch_failed",
                            source_id=str(source.id),
                            source_type=source.source_type,
                            error_type=type(exc).__name__,
                        )

                fetched_count = len(raw_candidates)
                lookback_hours = max(168, self._settings.news_freshness_hours)
                since_utc = now - timedelta(hours=lookback_hours)
                recent_fps = await self._repository.list_recent_fingerprints(
                    since_utc=since_utc,
                    limit=5000,
                )
                seen_url_hashes: set[str] = {fp.url_hash for fp in recent_fps}
                seen_simhashes: list[int] = [fp.simhash for fp in recent_fps]

                unique_fresh: list[FetchedCandidate] = []
                for candidate in raw_candidates:
                    if not is_within_freshness_window(
                        candidate.published_at,
                        now=now,
                        freshness_hours=self._settings.news_freshness_hours,
                    ):
                        dropped_count += 1
                        continue

                    if candidate.url_hash in seen_url_hashes or any(
                        hamming_distance(candidate.simhash, existing_sim)
                        <= self._settings.news_simhash_max_distance
                        for existing_sim in seen_simhashes
                    ):
                        deduplicated_count += 1
                        continue

                    seen_url_hashes.add(candidate.url_hash)
                    seen_simhashes.append(candidate.simhash)
                    unique_fresh.append(candidate)

                curation_batch = unique_fresh[: self._settings.news_max_curations_per_run]
                if len(unique_fresh) > len(curation_batch):
                    dropped_count += len(unique_fresh) - len(curation_batch)

                to_insert: list[NewArticleData] = []
                semaphore = asyncio.Semaphore(self._llm_settings.max_concurrency)

                async def _curate_one(
                    cand: FetchedCandidate,
                ) -> tuple[FetchedCandidate, NewArticleData | None]:
                    async with semaphore:
                        result = await self._curator.curate(
                            CurationInput(
                                title=cand.title,
                                source_name=cand.source_name,
                                published_at=cand.published_at,
                                raw_content=cand.raw_content,
                            )
                        )
                        if not result.should_persist:
                            return cand, None
                        return (
                            cand,
                            NewArticleData(
                                source_id=cand.source_id,
                                source_type=cand.source_type,
                                source_name=cand.source_name,
                                canonical_url=cand.canonical_url,
                                url_hash=cand.url_hash,
                                simhash=cand.simhash,
                                title=cand.title,
                                raw_content=cand.raw_content,
                                summary=result.summary,
                                long_summary=result.long_summary,
                                tags=result.tags,
                                importance_score=result.importance_score,
                                published_at=cand.published_at,
                                fetched_at=cand.fetched_at,
                                metadata_json=cand.metadata_json,
                            ),
                        )

                curation_tasks = [_curate_one(cand) for cand in curation_batch]
                results = await asyncio.gather(*curation_tasks, return_exceptions=True)
                for item in results:
                    if isinstance(item, asyncio.CancelledError):
                        raise item
                    if isinstance(item, LlmNotConfiguredError):
                        raise item
                    if isinstance(item, BaseException):
                        failed_count += 1
                        log_event(
                            logger,
                            logging.WARNING,
                            "news_candidate_curation_failed",
                            error_type=type(item).__name__,
                            is_upstream=isinstance(item, LlmUpstreamError),
                        )
                        continue

                    _, article_data = item
                    if article_data is None:
                        dropped_count += 1
                    else:
                        to_insert.append(article_data)

                inserted = await self._repository.insert_articles_and_mark_sources(
                    articles=to_insert,
                    touched_source_ids=touched_source_ids,
                    fetched_at=now,
                )
                curated_count = len(inserted)

                completed = await self._repository.complete_ingestion_run(
                    run.id,
                    fetched_count=fetched_count,
                    deduplicated_count=deduplicated_count,
                    curated_count=curated_count,
                    dropped_count=dropped_count,
                    failed_count=failed_count,
                )
                log_event(
                    logger,
                    logging.INFO,
                    "news_sync_completed",
                    actor_id=str(actor.user_id),
                    run_id=str(completed.id),
                    fetched_count=fetched_count,
                    deduplicated_count=deduplicated_count,
                    curated_count=curated_count,
                    dropped_count=dropped_count,
                    failed_count=failed_count,
                )
                return completed

        except LlmNotConfiguredError as exc:
            await self._repository.fail_ingestion_run(
                run.id,
                error_summary="LLM_API_KEY is not configured.",
                fetched_count=fetched_count,
                deduplicated_count=deduplicated_count,
                curated_count=curated_count,
                dropped_count=dropped_count,
                failed_count=failed_count,
            )
            raise exc
        except Exception as exc:
            await self._repository.fail_ingestion_run(
                run.id,
                error_summary=type(exc).__name__,
                fetched_count=fetched_count,
                deduplicated_count=deduplicated_count,
                curated_count=curated_count,
                dropped_count=dropped_count,
                failed_count=failed_count,
            )
            raise

    async def get_latest_sync_run(self, *, actor: ActorContext) -> IngestionRunRecord | None:
        _ = actor
        return await self._repository.get_latest_ingestion_run()

    async def list_brief_dates(
        self,
        *,
        actor: ActorContext,
        tz_name: str | None = None,
        limit: int = 30,
    ) -> tuple[str, list[BriefDateCount]]:
        _ = actor
        resolved_tz, _ = resolve_timezone(tz_name, default_tz=self._settings.timezone)
        bounded_limit = max(1, min(limit, 90))
        buckets = await self._repository.list_brief_dates(tz_name=resolved_tz, limit=bounded_limit)
        return resolved_tz, buckets

    async def get_daily_brief(
        self,
        *,
        actor: ActorContext,
        brief_date: date | None = None,
        tz_name: str | None = None,
        source_type: str | None = None,
        category: str | None = None,
        source_id: UUID | None = None,
        tag: str | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[date, str, list[ArticleRecord], int, BriefFacets]:
        _ = actor
        resolved_tz, owner_tz = resolve_timezone(tz_name, default_tz=self._settings.timezone)
        now_utc = datetime.now(UTC)

        if brief_date is not None:
            target_date = brief_date
            start_local = datetime.combine(target_date, time.min, tzinfo=owner_tz)
            start_utc = start_local.astimezone(UTC)
            end_utc = (start_local + timedelta(days=1)).astimezone(UTC)
        else:
            target_date = now_utc.astimezone(owner_tz).date()
            start_utc = now_utc - timedelta(hours=self._settings.news_freshness_hours)
            end_utc = now_utc + timedelta(minutes=5)

        bounded_limit = max(1, min(limit, 100))
        bounded_offset = max(0, min(offset, 10_000))
        bounded_query = query.strip()[:200] if query else None

        articles, total = await self._repository.list_articles_for_window(
            start_utc=start_utc,
            end_utc=end_utc,
            limit=bounded_limit,
            offset=bounded_offset,
            source_type=source_type,
            category=category.strip() if category else None,
            source_id=source_id,
            tag=tag.strip() if tag else None,
            query=bounded_query,
        )
        facets = await self._repository.get_brief_facets(start_utc=start_utc, end_utc=end_utc)
        return target_date, resolved_tz, articles, total, facets

    async def get_article_detail(self, *, actor: ActorContext, article_id: UUID) -> ArticleRecord:
        _ = actor
        article = await self._repository.get_article_by_id(article_id)
        if article is None:
            raise ArticleNotFoundError("The requested article does not exist.")
        cleaned_body = sanitize_article_body(article.raw_content)
        return replace(article, raw_content=cleaned_body)

    async def search_articles(
        self, *, actor: ActorContext, query: str, limit: int = 10
    ) -> list[ArticleRecord]:
        _ = actor
        bounded_limit = max(1, min(limit, 50))
        if not query.strip():
            return []
        return await self._repository.search_articles(query=query, limit=bounded_limit)

    async def list_trending_repos(
        self, *, actor: ActorContext, limit: int = 10
    ) -> list[ArticleRecord]:
        _ = actor
        bounded_limit = max(1, min(limit, 50))
        return await self._repository.list_trending_repos(limit=bounded_limit)
