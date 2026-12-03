"""HTTP request and response schemas for the `/api/v1/news` endpoints."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.modules.news.ports import ArticleRecord, IngestionRunRecord


class SyncRunResponse(BaseModel):
    """Serialized ingestion sync execution summary."""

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

    @classmethod
    def from_record(cls, record: IngestionRunRecord) -> SyncRunResponse:
        return cls(
            id=record.id,
            trigger_type=record.trigger_type,
            status=record.status,
            fetched_count=record.fetched_count,
            deduplicated_count=record.deduplicated_count,
            curated_count=record.curated_count,
            dropped_count=record.dropped_count,
            failed_count=record.failed_count,
            error_summary=record.error_summary,
            started_at=record.started_at,
            finished_at=record.finished_at,
        )


class SyncRunEnvelope(BaseModel):
    """Response payload for triggering a manual sync."""

    run: SyncRunResponse


class LatestSyncRunEnvelope(BaseModel):
    """Response payload for querying the most recent sync status."""

    run: SyncRunResponse | None


class RelatedSourceResponse(BaseModel):
    """Sibling source attribution merged via Stage 2 Signal Heat."""

    source_name: str
    canonical_url: str
    source_type: str | None = None
    title: str | None = None


def _map_related_sources(raw_items: tuple[dict[str, str], ...]) -> list[RelatedSourceResponse]:
    mapped: list[RelatedSourceResponse] = []
    for item in raw_items:
        source_name = item.get("source_name")
        canonical_url = item.get("canonical_url")
        if source_name and canonical_url:
            mapped.append(
                RelatedSourceResponse(
                    source_name=source_name,
                    canonical_url=canonical_url,
                    source_type=item.get("source_type"),
                    title=item.get("title"),
                )
            )
    return mapped


class ArticleSummaryResponse(BaseModel):
    """Article card payload returned inside the Daily Brief list."""

    id: UUID
    source_id: UUID | None
    source_type: str
    source_name: str
    canonical_url: str
    title: str
    summary: str
    long_summary: str | None
    tags: list[str]
    importance_score: int
    signal_heat_count: int
    related_sources: list[RelatedSourceResponse] = Field(default_factory=list)
    published_at: datetime
    fetched_at: datetime

    @classmethod
    def from_record(cls, record: ArticleRecord) -> ArticleSummaryResponse:
        return cls(
            id=record.id,
            source_id=record.source_id,
            source_type=record.source_type,
            source_name=record.source_name,
            canonical_url=record.canonical_url,
            title=record.title,
            summary=record.summary,
            long_summary=record.long_summary,
            tags=list(record.tags),
            importance_score=record.importance_score,
            signal_heat_count=record.signal_heat_count,
            related_sources=_map_related_sources(record.related_sources_json),
            published_at=record.published_at,
            fetched_at=record.fetched_at,
        )


class ArticleDetailResponse(ArticleSummaryResponse):
    """Full Article detail including sanitized body text and sibling attributions."""

    raw_content: str

    @classmethod
    def from_detail_record(cls, record: ArticleRecord) -> ArticleDetailResponse:
        return cls(
            id=record.id,
            source_id=record.source_id,
            source_type=record.source_type,
            source_name=record.source_name,
            canonical_url=record.canonical_url,
            title=record.title,
            summary=record.summary,
            long_summary=record.long_summary,
            tags=list(record.tags),
            importance_score=record.importance_score,
            signal_heat_count=record.signal_heat_count,
            related_sources=_map_related_sources(record.related_sources_json),
            published_at=record.published_at,
            fetched_at=record.fetched_at,
            raw_content=record.raw_content,
        )


class DailyBriefResponse(BaseModel):
    """Paginated Daily Brief response for a specific calendar day."""

    date: str
    timezone: str
    total: int
    limit: int
    offset: int
    articles: list[ArticleSummaryResponse]
