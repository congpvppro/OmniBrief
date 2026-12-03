"""HTTP request and response schemas for the `/api/v1/news` endpoints."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel

from app.modules.news.ports import (
    ArticleRecord,
    BriefDateCount,
    BriefFacets,
    BriefSourceFacet,
    IngestionRunRecord,
)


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
            published_at=record.published_at,
            fetched_at=record.fetched_at,
        )


class ArticleDetailResponse(ArticleSummaryResponse):
    """Full Article detail including sanitized body text and sibling attributions."""

    raw_content: str
    related_sources: list[dict[str, str]]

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
            published_at=record.published_at,
            fetched_at=record.fetched_at,
            raw_content=record.raw_content,
            related_sources=list(record.related_sources_json),
        )


class BriefDateBucketResponse(BaseModel):
    """Timezone-aware calendar day bucket with Article count."""

    date: str
    count: int

    @classmethod
    def from_record(cls, record: BriefDateCount) -> BriefDateBucketResponse:
        return cls(date=record.brief_date.isoformat(), count=record.count)


class BriefDatesResponse(BaseModel):
    """Response payload listing available Daily Brief dates and counts."""

    timezone: str
    dates: list[BriefDateBucketResponse]


class BriefSourceOption(BaseModel):
    """Selectable Source filter option within a Daily Brief window."""

    id: UUID
    name: str
    source_type: str
    category: str

    @classmethod
    def from_record(cls, record: BriefSourceFacet) -> BriefSourceOption:
        return cls(
            id=record.id,
            name=record.name,
            source_type=record.source_type,
            category=record.category,
        )


class BriefFacetsResponse(BaseModel):
    """Available filter dimensions for a Daily Brief window."""

    categories: list[str]
    source_types: list[str]
    sources: list[BriefSourceOption]
    tags: list[str]

    @classmethod
    def from_record(cls, record: BriefFacets) -> BriefFacetsResponse:
        return cls(
            categories=list(record.categories),
            source_types=list(record.source_types),
            sources=[BriefSourceOption.from_record(src) for src in record.sources],
            tags=list(record.tags),
        )


class DailyBriefResponse(BaseModel):
    """Paginated Daily Brief response for a specific calendar day."""

    date: str
    timezone: str
    total: int
    limit: int
    offset: int
    articles: list[ArticleSummaryResponse]
    facets: BriefFacetsResponse
