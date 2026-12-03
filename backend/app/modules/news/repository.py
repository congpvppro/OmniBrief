"""PostgreSQL repository implementation for the `news` module."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import DatabaseUnavailableError, database_error_detail
from app.core.logging import log_event
from app.modules.news.domain import DefaultSourceSeed, canonicalize_url
from app.modules.news.errors import DuplicateSourceUrlError
from app.modules.news.models import IngestionRunModel, NewsArticleModel, SourceModel
from app.modules.news.ports import (
    ArticleRecord,
    IngestionRunRecord,
    NewArticleData,
    NewSourceData,
    RecentArticleFingerprint,
    SourceRecord,
    SyncTriggerType,
)

logger = logging.getLogger("omnibrief.news.repository")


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
                "is_enabled": True,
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
    ) -> list[ArticleRecord]:
        inserted: list[ArticleRecord] = []
        async with self._session_scope(write=True) as session:
            if articles:
                rows = [
                    {
                        "id": uuid4(),
                        "source_id": item.source_id,
                        "source_type": item.source_type,
                        "source_name": item.source_name,
                        "canonical_url": item.canonical_url,
                        "url_hash": item.url_hash,
                        "simhash": item.simhash,
                        "title": item.title,
                        "raw_content": item.raw_content,
                        "summary": item.summary,
                        "long_summary": item.long_summary,
                        "tags": list(item.tags),
                        "importance_score": item.importance_score,
                        "signal_heat_count": 1,
                        "related_sources_json": [],
                        "metadata_json": dict(item.metadata_json),
                        "published_at": item.published_at,
                        "fetched_at": item.fetched_at,
                    }
                    for item in articles
                ]
                stmt = (
                    pg_insert(NewsArticleModel)
                    .values(rows)
                    .on_conflict_do_nothing(index_elements=[NewsArticleModel.url_hash])
                    .returning(NewsArticleModel)
                )
                inserted_models = (await session.execute(stmt)).scalars().all()
                inserted = [_to_article_record(row) for row in inserted_models]

            if touched_source_ids:
                await session.execute(
                    update(SourceModel)
                    .where(SourceModel.id.in_(list(touched_source_ids)))
                    .values(last_fetched_at=fetched_at, updated_at=fetched_at)
                )
        return inserted

    async def get_latest_ingestion_run(self) -> IngestionRunRecord | None:
        stmt = select(IngestionRunModel).order_by(IngestionRunModel.started_at.desc()).limit(1)
        async with self._session_scope() as session:
            row = (await session.execute(stmt)).scalar_one_or_none()
            return _to_run_record(row) if row is not None else None

    async def list_articles_for_window(
        self,
        *,
        start_utc: datetime,
        end_utc: datetime,
        limit: int,
        offset: int,
    ) -> tuple[list[ArticleRecord], int]:
        window_filter = (
            NewsArticleModel.published_at >= start_utc,
            NewsArticleModel.published_at < end_utc,
        )
        list_stmt = (
            select(NewsArticleModel)
            .where(*window_filter)
            .order_by(
                NewsArticleModel.importance_score.desc(),
                NewsArticleModel.published_at.desc(),
            )
            .limit(limit)
            .offset(offset)
        )
        count_stmt = select(func.count(NewsArticleModel.id)).where(*window_filter)
        async with self._session_scope() as session:
            rows = (await session.execute(list_stmt)).scalars().all()
            total = int((await session.execute(count_stmt)).scalar_one())
            return [_to_article_record(row) for row in rows], total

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
                NewsArticleModel.published_at.desc(),
            )
            .limit(limit)
        )
        async with self._session_scope() as session:
            rows = (await session.execute(stmt)).scalars().all()
            return [_to_article_record(row) for row in rows]
