"""PostgreSQL repository implementation for the `news` module."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import and_, any_, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import AppError, DatabaseUnavailableError, database_error_detail
from app.core.logging import log_event
from app.modules.news.domain import (
    SEMANTIC_DEDUP_OVERALL_THRESHOLD,
    SEMANTIC_DEDUP_RECENT_HOURS,
    SEMANTIC_DEDUP_RECENT_THRESHOLD,
    DefaultSourceSeed,
    canonicalize_url,
)
from app.modules.news.errors import DuplicateSourceUrlError
from app.modules.news.models import (
    IngestionRunModel,
    NewsArticleModel,
    ScraperCredentialModel,
    SourceModel,
)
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

logger = logging.getLogger("omnibrief.news.repository")
_NEWS_SYNC_ADVISORY_LOCK_KEY = 5_714_348_224_014_735_187


def _to_source_record(row: SourceModel) -> SourceRecord:
    return SourceRecord(
        id=row.id,
        name=row.name,
        source_type=row.source_type,
        url=row.url,
        category=row.category,
        is_enabled=row.is_enabled,
        config_json=dict(row.config_json),
        last_fetched_at=row.last_fetched_at,
    )


def _to_article_record(row: NewsArticleModel) -> ArticleRecord:
    return ArticleRecord(
        id=row.id,
        source_id=row.source_id,
        source_type=row.source_type,
        source_name=row.source_name,
        canonical_url=row.canonical_url,
        url_hash=row.url_hash,
        simhash=row.simhash,
        title=row.title,
        raw_content=row.raw_content,
        summary=row.summary,
        long_summary=row.long_summary,
        tags=tuple(row.tags),
        importance_score=row.importance_score,
        signal_heat_count=row.signal_heat_count,
        related_sources_json=tuple(dict(item) for item in row.related_sources_json),
        metadata_json=dict(row.metadata_json),
        published_at=row.published_at,
        fetched_at=row.fetched_at,
    )


def _to_run_record(row: IngestionRunModel) -> IngestionRunRecord:
    return IngestionRunRecord(
        id=row.id,
        trigger_type=row.trigger_type,
        status=row.status,
        fetched_count=row.fetched_count,
        deduplicated_count=row.deduplicated_count,
        curated_count=row.curated_count,
        dropped_count=row.dropped_count,
        failed_count=row.failed_count,
        error_summary=row.error_summary,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


def _to_credential_record(row: ScraperCredentialModel) -> StoredScraperCredential:
    return StoredScraperCredential(
        id=row.id,
        owner_id=row.owner_id,
        provider=cast(ScraperProvider, row.provider),
        encrypted_payload=row.encrypted_payload,
        cookie_count=row.cookie_count,
        status=row.status,
        status_detail=row.status_detail,
        last_verified_at=row.last_verified_at,
        updated_at=row.updated_at,
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class SqlNewsRepository:
    """Async SQLAlchemy 2.x repository owning PostgreSQL persistence for `news`."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @asynccontextmanager
    async def _session_scope(self, *, write: bool = False) -> AsyncIterator[AsyncSession]:
        try:
            async with self._session_factory() as session:
                if write:
                    async with session.begin():
                        yield session
                else:
                    yield session
        except (AppError, IntegrityError):
            raise
        except (ConnectionError, TimeoutError, OSError, SQLAlchemyError) as exc:
            log_event(
                logger,
                logging.ERROR,
                "news_repository_db_error",
                error_type=type(exc).__name__,
            )
            detail = database_error_detail(exc)
            raise DatabaseUnavailableError(detail) from exc

    async def seed_default_sources(self, seeds: Sequence[DefaultSourceSeed]) -> int:
        if not seeds:
            return 0
        now = datetime.now(UTC)
        rows: list[dict[str, object]] = [
            {
                "id": uuid4(),
                "name": seed.name,
                "source_type": seed.source_type,
                "url": canonicalize_url(seed.url),
                "category": seed.category,
                "is_enabled": seed.is_enabled,
                "config_json": {},
                "last_fetched_at": None,
                "created_at": now,
                "updated_at": now,
            }
            for seed in seeds
        ]
        stmt = (
            pg_insert(SourceModel)
            .values(rows)
            .on_conflict_do_nothing(index_elements=[SourceModel.url])
            .returning(SourceModel.id)
        )
        async with self._session_scope(write=True) as session:
            result = await session.execute(stmt)
            return len(result.scalars().all())

    async def list_sources(self) -> list[SourceRecord]:
        stmt = select(SourceModel).order_by(SourceModel.name.asc(), SourceModel.created_at.asc())
        async with self._session_scope() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_source_record(row) for row in rows]

    async def create_source(self, data: NewSourceData) -> SourceRecord:
        now = datetime.now(UTC)
        row = SourceModel(
            id=uuid4(),
            name=data.name,
            source_type=data.source_type,
            url=data.url,
            category=data.category,
            is_enabled=data.is_enabled,
            config_json=dict(data.config_json),
            last_fetched_at=None,
            created_at=now,
            updated_at=now,
        )
        try:
            async with self._session_scope(write=True) as session:
                existing = (
                    await session.execute(select(SourceModel.id).where(SourceModel.url == data.url))
                ).scalar_one_or_none()
                if existing is not None:
                    raise DuplicateSourceUrlError("A Source with this URL already exists.")
                session.add(row)
                await session.flush()
                return _to_source_record(row)
        except IntegrityError as exc:
            raise DuplicateSourceUrlError("A Source with this URL already exists.") from exc

    async def update_source(
        self,
        *,
        source_id: UUID,
        name: str | None = None,
        url: str | None = None,
        category: str | None = None,
        is_enabled: bool | None = None,
    ) -> SourceRecord | None:
        values: dict[str, object] = {"updated_at": datetime.now(UTC)}
        if name is not None:
            values["name"] = name
        if url is not None:
            values["url"] = url
        if category is not None:
            values["category"] = category
        if is_enabled is not None:
            values["is_enabled"] = is_enabled

        try:
            async with self._session_scope(write=True) as session:
                if url is not None:
                    conflict = (
                        await session.execute(
                            select(SourceModel.id).where(
                                SourceModel.url == url,
                                SourceModel.id != source_id,
                            )
                        )
                    ).scalar_one_or_none()
                    if conflict is not None:
                        raise DuplicateSourceUrlError("A Source with this URL already exists.")

                stmt = (
                    update(SourceModel)
                    .where(SourceModel.id == source_id)
                    .values(**values)
                    .returning(SourceModel)
                )
                updated = (await session.execute(stmt)).scalar_one_or_none()
                return _to_source_record(updated) if updated is not None else None
        except IntegrityError as exc:
            raise DuplicateSourceUrlError("A Source with this URL already exists.") from exc

    async def delete_source(self, *, source_id: UUID) -> bool:
        stmt = delete(SourceModel).where(SourceModel.id == source_id).returning(SourceModel.id)
        async with self._session_scope(write=True) as session:
            deleted_id = (await session.execute(stmt)).scalar_one_or_none()
            return deleted_id is not None

    async def list_enabled_sources(
        self, *, source_types: Sequence[str] | None = None
    ) -> list[SourceRecord]:
        stmt = select(SourceModel).where(SourceModel.is_enabled.is_(True))
        if source_types is not None:
            stmt = stmt.where(SourceModel.source_type.in_(list(source_types)))
        stmt = stmt.order_by(SourceModel.name.asc())
        async with self._session_scope() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_source_record(row) for row in rows]

    async def list_recent_fingerprints(
        self, *, since_utc: datetime, limit: int = 5000
    ) -> list[RecentArticleFingerprint]:
        stmt = (
            select(NewsArticleModel.url_hash, NewsArticleModel.simhash)
            .where(NewsArticleModel.fetched_at >= since_utc)
            .order_by(NewsArticleModel.fetched_at.desc())
            .limit(limit)
        )
        async with self._session_scope() as session:
            rows = (await session.execute(stmt)).all()
            return [
                RecentArticleFingerprint(url_hash=row.url_hash, simhash=int(row.simhash))
                for row in rows
            ]

    @asynccontextmanager
    async def sync_execution_lock(
        self,
        *,
        trigger_type: SyncTriggerType,
        stale_after_seconds: float,
    ) -> AsyncIterator[SyncRunAcquisition]:
        """Acquire a PostgreSQL advisory lock + durable `running` row without holding an open TX."""
        lock_held = False
        acquisition: SyncRunAcquisition | None = None
        lock_session: AsyncSession | None = None

        async with AsyncExitStack() as stack:
            try:
                lock_session = await stack.enter_async_context(self._session_factory())
                now = datetime.now(UTC)
                stale_cutoff = now - timedelta(seconds=stale_after_seconds)

                async with lock_session.begin():
                    got_lock = bool(
                        (
                            await lock_session.execute(
                                text("SELECT pg_try_advisory_lock(:key)"),
                                {"key": _NEWS_SYNC_ADVISORY_LOCK_KEY},
                            )
                        ).scalar_one()
                    )
                    if got_lock:
                        lock_held = True
                        running_rows = (
                            (
                                await lock_session.execute(
                                    select(IngestionRunModel)
                                    .where(IngestionRunModel.status == "running")
                                    .order_by(IngestionRunModel.started_at.desc())
                                )
                            )
                            .scalars()
                            .all()
                        )
                        fresh_running = next(
                            (row for row in running_rows if row.started_at >= stale_cutoff),
                            None,
                        )
                        stale_ids = [
                            row.id for row in running_rows if row.started_at < stale_cutoff
                        ]
                        if stale_ids:
                            await lock_session.execute(
                                update(IngestionRunModel)
                                .where(IngestionRunModel.id.in_(stale_ids))
                                .values(
                                    status="failed",
                                    error_summary="Recovered stale running sync.",
                                    finished_at=now,
                                )
                            )
                        if fresh_running is not None:
                            await lock_session.execute(
                                text("SELECT pg_advisory_unlock(:key)"),
                                {"key": _NEWS_SYNC_ADVISORY_LOCK_KEY},
                            )
                            lock_held = False
                            acquisition = SyncRunAcquisition(
                                run=_to_run_record(fresh_running),
                                acquired=False,
                            )
                        else:
                            new_run = IngestionRunModel(
                                id=uuid4(),
                                trigger_type=trigger_type,
                                status="running",
                                fetched_count=0,
                                deduplicated_count=0,
                                curated_count=0,
                                dropped_count=0,
                                failed_count=0,
                                error_summary=None,
                                started_at=now,
                                finished_at=None,
                            )
                            lock_session.add(new_run)
                            await lock_session.flush()
                            acquisition = SyncRunAcquisition(
                                run=_to_run_record(new_run),
                                acquired=True,
                            )
            except DatabaseUnavailableError:
                if lock_session is not None and lock_held:
                    await self._unlock_session_safely(lock_session)
                raise
            except (ConnectionError, TimeoutError, OSError, SQLAlchemyError) as exc:
                if lock_session is not None and lock_held:
                    await self._unlock_session_safely(lock_session)
                log_event(
                    logger,
                    logging.ERROR,
                    "news_repository_db_error",
                    error_type=type(exc).__name__,
                )
                raise DatabaseUnavailableError(database_error_detail(exc)) from exc
            except BaseException:
                if lock_session is not None and lock_held:
                    await self._unlock_session_safely(lock_session)
                raise

            if not lock_held:
                await stack.aclose()
                if acquisition is None:
                    active_run = await self._wait_for_active_running_run()
                    if active_run is None:
                        active_run = await self.get_latest_ingestion_run()
                    if active_run is None:
                        raise DatabaseUnavailableError(
                            "Sync lock is held by another worker, but no active sync run was found."
                        )
                    acquisition = SyncRunAcquisition(run=active_run, acquired=False)
                yield acquisition
                return

            assert acquisition is not None
            assert lock_session is not None
            try:
                yield acquisition
            finally:
                await self._unlock_session_safely(lock_session)

    async def _wait_for_active_running_run(self) -> IngestionRunRecord | None:
        for attempt in range(5):
            async with self._session_scope() as session:
                row = (
                    await session.execute(
                        select(IngestionRunModel)
                        .where(IngestionRunModel.status == "running")
                        .order_by(IngestionRunModel.started_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if row is not None:
                    return _to_run_record(row)
            if attempt < 4:
                await asyncio.sleep(0.02)
        return None

    async def _unlock_session_safely(self, lock_session: AsyncSession) -> None:
        cleanup_errors = (
            ConnectionError,
            TimeoutError,
            OSError,
            SQLAlchemyError,
            asyncio.CancelledError,
        )
        try:
            await self._unlock_session(lock_session)
        except cleanup_errors as exc:
            cancelled_exc = exc if isinstance(exc, asyncio.CancelledError) else None
            try:
                await lock_session.invalidate()
            except asyncio.CancelledError as inv_exc:
                if cancelled_exc is None:
                    cancelled_exc = inv_exc
            except (ConnectionError, TimeoutError, OSError, SQLAlchemyError):
                pass
            if cancelled_exc is exc:
                raise
            if cancelled_exc is not None:
                raise cancelled_exc from exc

    @staticmethod
    async def _unlock_session(lock_session: AsyncSession) -> None:
        await lock_session.execute(
            text("SELECT pg_advisory_unlock(:key)"),
            {"key": _NEWS_SYNC_ADVISORY_LOCK_KEY},
        )
        await lock_session.commit()

    async def create_ingestion_run(self, *, trigger_type: SyncTriggerType) -> IngestionRunRecord:
        run = IngestionRunModel(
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
        async with self._session_scope(write=True) as session:
            session.add(run)
            await session.flush()
            return _to_run_record(run)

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
        stmt = (
            update(IngestionRunModel)
            .where(IngestionRunModel.id == run_id)
            .values(
                fetched_count=fetched_count,
                deduplicated_count=deduplicated_count,
                curated_count=curated_count,
                dropped_count=dropped_count,
                failed_count=failed_count,
            )
            .returning(IngestionRunModel)
        )
        async with self._session_scope(write=True) as session:
            updated = (await session.execute(stmt)).scalar_one()
            return _to_run_record(updated)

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
        return await self._finish_run(
            run_id,
            status="completed",
            error_summary=None,
            fetched_count=fetched_count,
            deduplicated_count=deduplicated_count,
            curated_count=curated_count,
            dropped_count=dropped_count,
            failed_count=failed_count,
        )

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
        return await self._finish_run(
            run_id,
            status="failed",
            error_summary=error_summary[:500],
            fetched_count=fetched_count,
            deduplicated_count=deduplicated_count,
            curated_count=curated_count,
            dropped_count=dropped_count,
            failed_count=failed_count,
        )

    async def _finish_run(
        self,
        run_id: UUID,
        *,
        status: str,
        error_summary: str | None,
        fetched_count: int,
        deduplicated_count: int,
        curated_count: int,
        dropped_count: int,
        failed_count: int,
    ) -> IngestionRunRecord:
        stmt = (
            update(IngestionRunModel)
            .where(IngestionRunModel.id == run_id)
            .values(
                status=status,
                error_summary=error_summary,
                fetched_count=fetched_count,
                deduplicated_count=deduplicated_count,
                curated_count=curated_count,
                dropped_count=dropped_count,
                failed_count=failed_count,
                finished_at=datetime.now(UTC),
            )
            .returning(IngestionRunModel)
        )
        async with self._session_scope(write=True) as session:
            updated = (await session.execute(stmt)).scalar_one()
            return _to_run_record(updated)

    async def insert_articles_and_mark_sources(
        self,
        *,
        articles: Sequence[NewArticleData],
        touched_source_ids: Sequence[UUID],
        fetched_at: datetime,
    ) -> PersistArticlesResult:
        inserted: list[ArticleRecord] = []
        merged_count = 0
        async with self._session_scope(write=True) as session:
            for item in articles:
                if item.embedding is not None:
                    matched_id = await self._find_semantic_match_id(
                        session,
                        embedding=list(item.embedding),
                        candidate_fetched_at=item.fetched_at,
                    )
                    if matched_id is not None:
                        merged_record, did_merge = await self._merge_signal_heat(
                            session,
                            primary_id=matched_id,
                            sibling=item,
                        )
                        if merged_record is not None:
                            inserted = [
                                merged_record if rec.id == merged_record.id else rec
                                for rec in inserted
                            ]
                        if did_merge:
                            merged_count += 1
                        continue

                stmt = (
                    pg_insert(NewsArticleModel)
                    .values(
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
                        tags=list(item.tags),
                        importance_score=item.importance_score,
                        signal_heat_count=1,
                        related_sources_json=[],
                        metadata_json=dict(item.metadata_json),
                        embedding=list(item.embedding) if item.embedding is not None else None,
                        published_at=item.published_at,
                        fetched_at=item.fetched_at,
                    )
                    .on_conflict_do_nothing(index_elements=[NewsArticleModel.url_hash])
                    .returning(NewsArticleModel)
                )
                row = (await session.execute(stmt)).scalar_one_or_none()
                if row is not None:
                    inserted.append(_to_article_record(row))

            if touched_source_ids:
                await session.execute(
                    update(SourceModel)
                    .where(SourceModel.id.in_(list(touched_source_ids)))
                    .values(last_fetched_at=fetched_at, updated_at=fetched_at)
                )
        return PersistArticlesResult(inserted=inserted, merged_count=merged_count)

    async def _find_semantic_match_id(
        self,
        session: AsyncSession,
        *,
        embedding: list[float],
        candidate_fetched_at: datetime,
    ) -> UUID | None:
        recent_cutoff = candidate_fetched_at - timedelta(hours=SEMANTIC_DEDUP_RECENT_HOURS)
        distance = NewsArticleModel.embedding.cosine_distance(embedding)
        similarity = 1.0 - distance
        tolerance = 1e-6
        stmt = (
            select(NewsArticleModel.id)
            .where(
                NewsArticleModel.embedding.is_not(None),
                or_(
                    similarity >= SEMANTIC_DEDUP_OVERALL_THRESHOLD - tolerance,
                    and_(
                        NewsArticleModel.published_at >= recent_cutoff,
                        similarity >= SEMANTIC_DEDUP_RECENT_THRESHOLD - tolerance,
                    ),
                ),
            )
            .order_by(distance.asc())
            .limit(1)
        )
        return (await session.execute(stmt)).scalar_one_or_none()

    async def _merge_signal_heat(
        self,
        session: AsyncSession,
        *,
        primary_id: UUID,
        sibling: NewArticleData,
    ) -> tuple[ArticleRecord | None, bool]:
        locked_row = (
            await session.execute(
                select(NewsArticleModel).where(NewsArticleModel.id == primary_id).with_for_update()
            )
        ).scalar_one_or_none()
        if locked_row is None:
            return None, False

        existing_urls = {locked_row.canonical_url}
        existing_urls.update(
            entry.get("canonical_url", "") for entry in locked_row.related_sources_json
        )
        if sibling.canonical_url in existing_urls:
            return _to_article_record(locked_row), False

        sibling_entry = {
            "source_name": sibling.source_name,
            "source_type": sibling.source_type,
            "canonical_url": sibling.canonical_url,
            "title": sibling.title,
        }
        updated_related = [*locked_row.related_sources_json, sibling_entry]
        updated_row = (
            await session.execute(
                update(NewsArticleModel)
                .where(NewsArticleModel.id == primary_id)
                .values(
                    signal_heat_count=NewsArticleModel.signal_heat_count + 1,
                    related_sources_json=updated_related,
                )
                .returning(NewsArticleModel)
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        return _to_article_record(updated_row), True

    async def get_latest_ingestion_run(self) -> IngestionRunRecord | None:
        stmt = select(IngestionRunModel).order_by(IngestionRunModel.started_at.desc()).limit(1)
        async with self._session_scope() as session:
            row = (await session.execute(stmt)).scalar_one_or_none()
            return _to_run_record(row) if row is not None else None

    async def purge_expired_articles(self, *, cutoff_utc: datetime) -> int:
        stmt = (
            delete(NewsArticleModel)
            .where(NewsArticleModel.fetched_at < cutoff_utc)
            .returning(NewsArticleModel.id)
        )
        async with self._session_scope(write=True) as session:
            deleted_ids = (await session.execute(stmt)).scalars().all()
            return len(deleted_ids)

    async def list_brief_dates(self, *, tz_name: str, limit: int = 30) -> list[BriefDateCount]:
        local_date_expr = func.date(func.timezone(tz_name, NewsArticleModel.published_at))
        stmt = (
            select(
                local_date_expr.label("brief_date"),
                func.count(NewsArticleModel.id).label("article_count"),
            )
            .group_by(local_date_expr)
            .order_by(local_date_expr.desc())
            .limit(limit)
        )
        async with self._session_scope() as session:
            rows = (await session.execute(stmt)).all()
            buckets: list[BriefDateCount] = []
            for row in rows:
                resolved_day = (
                    row.brief_date
                    if isinstance(row.brief_date, date)
                    else date.fromisoformat(str(row.brief_date))
                )
                buckets.append(
                    BriefDateCount(brief_date=resolved_day, count=int(row.article_count))
                )
            return buckets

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
        filters: list[object] = [
            NewsArticleModel.published_at >= start_utc,
            NewsArticleModel.published_at < end_utc,
        ]
        if source_type:
            filters.append(NewsArticleModel.source_type == source_type)
        if source_id is not None:
            filters.append(NewsArticleModel.source_id == source_id)
        if category:
            source_category_match = NewsArticleModel.source_id.in_(
                select(SourceModel.id).where(SourceModel.category == category)
            )
            if category == "Other":
                filters.append(or_(NewsArticleModel.source_id.is_(None), source_category_match))
            else:
                filters.append(source_category_match)
        if tag:
            normalized_tag = tag.strip().lower()
            if normalized_tag:
                filters.append(normalized_tag == any_(NewsArticleModel.tags))
        if query:
            trimmed = query.strip()
            if trimmed:
                pattern = f"%{_escape_like(trimmed)}%"
                filters.append(
                    or_(
                        NewsArticleModel.title.ilike(pattern, escape="\\"),
                        NewsArticleModel.summary.ilike(pattern, escape="\\"),
                        NewsArticleModel.source_name.ilike(pattern, escape="\\"),
                        func.array_to_string(NewsArticleModel.tags, " ").ilike(
                            pattern, escape="\\"
                        ),
                    )
                )

        list_stmt = (
            select(NewsArticleModel)
            .where(*filters)  # type: ignore[arg-type]
            .order_by(
                NewsArticleModel.importance_score.desc(),
                NewsArticleModel.signal_heat_count.desc(),
                NewsArticleModel.published_at.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(NewsArticleModel.id)).where(*filters)  # type: ignore[arg-type]
        async with self._session_scope() as session:
            rows = (await session.execute(list_stmt)).scalars().all()
            total = int((await session.execute(count_stmt)).scalar_one())
            return [_to_article_record(row) for row in rows], total

    async def get_brief_facets(self, *, start_utc: datetime, end_utc: datetime) -> BriefFacets:
        window_filter = (
            NewsArticleModel.published_at >= start_utc,
            NewsArticleModel.published_at < end_utc,
        )
        sources_stmt = (
            select(
                NewsArticleModel.source_id,
                NewsArticleModel.source_name,
                NewsArticleModel.source_type,
                SourceModel.category,
            )
            .outerjoin(SourceModel, NewsArticleModel.source_id == SourceModel.id)
            .where(*window_filter)
            .distinct()
        )
        tags_stmt = (
            select(func.unnest(NewsArticleModel.tags).label("tag"))
            .where(*window_filter)
            .distinct()
            .limit(200)
        )
        async with self._session_scope() as session:
            source_rows = (await session.execute(sources_stmt)).all()
            tag_rows: Sequence[object] = (await session.execute(tags_stmt)).scalars().all()

        categories_set: set[str] = set()
        source_types_set: set[str] = set()
        sources_by_key: dict[tuple[UUID | None, str], BriefSourceFacet] = {}
        for row in source_rows:
            cat = str(row.category) if row.category else "Other"
            categories_set.add(cat)
            source_types_set.add(str(row.source_type))
            if row.source_id is not None:
                key = (row.source_id, str(row.source_name))
                sources_by_key[key] = BriefSourceFacet(
                    id=row.source_id,
                    name=str(row.source_name),
                    source_type=str(row.source_type),
                    category=cat,
                )

        sorted_sources = tuple(sorted(sources_by_key.values(), key=lambda s: s.name.lower()))
        sorted_tags = tuple(sorted({str(t) for t in tag_rows if str(t).strip()}))
        return BriefFacets(
            categories=tuple(sorted(categories_set)),
            source_types=tuple(sorted(source_types_set)),
            sources=sorted_sources,
            tags=sorted_tags,
        )

    async def get_article_by_id(self, article_id: UUID) -> ArticleRecord | None:
        stmt = select(NewsArticleModel).where(NewsArticleModel.id == article_id)
        async with self._session_scope() as session:
            row = (await session.execute(stmt)).scalar_one_or_none()
            return _to_article_record(row) if row is not None else None

    async def search_articles(self, *, query: str, limit: int) -> list[ArticleRecord]:
        pattern = f"%{query.strip()}%"
        stmt = (
            select(NewsArticleModel)
            .where(
                or_(
                    NewsArticleModel.title.ilike(pattern),
                    NewsArticleModel.summary.ilike(pattern),
                    func.array_to_string(NewsArticleModel.tags, " ").ilike(pattern),
                )
            )
            .order_by(
                NewsArticleModel.importance_score.desc(),
                NewsArticleModel.signal_heat_count.desc(),
                NewsArticleModel.published_at.desc(),
            )
            .limit(limit)
        )
        async with self._session_scope() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_article_record(row) for row in rows]

    async def list_trending_repos(self, *, limit: int) -> list[ArticleRecord]:
        stmt = (
            select(NewsArticleModel)
            .where(NewsArticleModel.source_type == "github_trending")
            .order_by(
                NewsArticleModel.importance_score.desc(),
                NewsArticleModel.signal_heat_count.desc(),
                NewsArticleModel.published_at.desc(),
            )
            .limit(limit)
        )
        async with self._session_scope() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_article_record(row) for row in rows]

    async def list_scraper_credentials(self, *, owner_id: UUID) -> list[StoredScraperCredential]:
        stmt = (
            select(ScraperCredentialModel)
            .where(ScraperCredentialModel.owner_id == owner_id)
            .order_by(ScraperCredentialModel.provider.asc())
        )
        async with self._session_scope() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_credential_record(row) for row in rows]

    async def get_scraper_credential(
        self, *, owner_id: UUID, provider: ScraperProvider
    ) -> StoredScraperCredential | None:
        stmt = select(ScraperCredentialModel).where(
            ScraperCredentialModel.owner_id == owner_id,
            ScraperCredentialModel.provider == provider,
        )
        async with self._session_scope() as session:
            row = (await session.execute(stmt)).scalar_one_or_none()
            return _to_credential_record(row) if row is not None else None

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
        stmt = (
            pg_insert(ScraperCredentialModel)
            .values(
                id=uuid4(),
                owner_id=owner_id,
                provider=provider,
                encrypted_payload=encrypted_payload,
                cookie_count=cookie_count,
                status=status,
                status_detail=status_detail,
                last_verified_at=last_verified_at,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_update(
                constraint="uq_scraper_credentials_owner_provider",
                set_={
                    "encrypted_payload": encrypted_payload,
                    "cookie_count": cookie_count,
                    "status": status,
                    "status_detail": status_detail,
                    "last_verified_at": last_verified_at,
                    "updated_at": now,
                },
            )
            .returning(ScraperCredentialModel)
        )
        async with self._session_scope(write=True) as session:
            row = (await session.execute(stmt)).scalar_one()
            return _to_credential_record(row)

    async def update_scraper_credential_status(
        self,
        *,
        owner_id: UUID,
        provider: ScraperProvider,
        status: str,
        status_detail: str | None,
        last_verified_at: datetime | None = None,
    ) -> None:
        now = datetime.now(UTC)
        values: dict[str, object] = {
            "status": status,
            "status_detail": status_detail,
            "updated_at": now,
        }
        if last_verified_at is not None:
            values["last_verified_at"] = last_verified_at
        stmt = (
            update(ScraperCredentialModel)
            .where(
                ScraperCredentialModel.owner_id == owner_id,
                ScraperCredentialModel.provider == provider,
            )
            .values(**values)
        )
        async with self._session_scope(write=True) as session:
            await session.execute(stmt)

    async def delete_scraper_credential(self, *, owner_id: UUID, provider: ScraperProvider) -> bool:
        stmt = (
            delete(ScraperCredentialModel)
            .where(
                ScraperCredentialModel.owner_id == owner_id,
                ScraperCredentialModel.provider == provider,
            )
            .returning(ScraperCredentialModel.id)
        )
        async with self._session_scope(write=True) as session:
            deleted = (await session.execute(stmt)).scalar_one_or_none()
            return deleted is not None
