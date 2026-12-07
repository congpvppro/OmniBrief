"""HTTP request and response schemas for the `/api/v1/news` endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.modules.news.ports import (
    ArticleRecord,
    BriefDateCount,
    BriefFacets,
    BriefSourceFacet,
    CredentialStatusType,
    IngestionRunRecord,
    ScraperCredentialRecord,
    ScraperProvider,
    SourceRecord,
)


def _strip_required(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Value must not be blank.")
    return cleaned


class SourceResponse(BaseModel):
    """Serialized upstream AI News Source."""

    id: UUID
    name: str
    source_type: str
    url: str
    category: str
    is_enabled: bool
    is_custom: bool
    last_fetched_at: datetime | None

    @classmethod
    def from_record(cls, record: SourceRecord) -> SourceResponse:
        return cls(
            id=record.id,
            name=record.name,
            source_type=record.source_type,
            url=record.url,
            category=record.category,
            is_enabled=record.is_enabled,
            is_custom=record.config_json.get("origin") == "custom",
            last_fetched_at=record.last_fetched_at,
        )


class SourceListResponse(BaseModel):
    """Collection of configured AI News Sources."""

    sources: list[SourceResponse]
    total: int


class CreateSourceRequest(BaseModel):
    """Payload for registering a custom AI News Source."""

    name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=1, max_length=2048)
    category: str = Field(default="Custom RSS", min_length=1, max_length=64)
    source_type: Literal["rss", "youtube", "reddit", "x_kol"] = "rss"
    is_enabled: bool = True

    @field_validator("name", "url", "category")
    @classmethod
    def _validate_non_blank(cls, value: str) -> str:
        return _strip_required(value)


class UpdateSourceRequest(BaseModel):
    """Partial update payload for toggling or editing a configured Source."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    url: str | None = Field(default=None, min_length=1, max_length=2048)
    category: str | None = Field(default=None, min_length=1, max_length=64)
    is_enabled: bool | None = None

    @field_validator("name", "url", "category")
    @classmethod
    def _validate_optional_non_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_required(value)


class SyncTriggerRequest(BaseModel):
    """Optional request body controlling synchronous vs background sync execution."""

    background: bool = False


class ScraperCookieInput(BaseModel):
    """Single authenticated cookie item submitted for scraper authentication."""

    name: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=4096)
    domain: str | None = Field(default=None, max_length=255)
    path: str = Field(default="/", min_length=1, max_length=255)
    secure: bool | None = None
    httpOnly: bool | None = None  # noqa: N815  # Chrome cookie JSON wire field
    sameSite: Literal["Strict", "Lax", "None"] | None = None  # noqa: N815  # Chrome cookie field


class UpsertScraperCredentialRequest(BaseModel):
    """Write-only payload accepting X cookie fields or a structured cookie list."""

    auth_token: str | None = Field(default=None, max_length=4096)
    ct0: str | None = Field(default=None, max_length=4096)
    cookies: list[ScraperCookieInput] | None = Field(default=None, max_length=50)

    def to_cookie_dicts(self, provider: ScraperProvider) -> list[dict[str, object]]:
        """Normalize incoming credential formats into Playwright-compatible cookie dicts."""
        if self.cookies is not None and len(self.cookies) > 0:
            return [item.model_dump(exclude_none=True) for item in self.cookies]
        if provider == "x" and (self.auth_token is not None or self.ct0 is not None):
            items: list[dict[str, object]] = []
            if self.auth_token and self.auth_token.strip():
                items.append(
                    {
                        "name": "auth_token",
                        "value": self.auth_token.strip(),
                        "domain": ".x.com",
                        "path": "/",
                        "secure": True,
                        "httpOnly": True,
                    }
                )
            if self.ct0 and self.ct0.strip():
                items.append(
                    {
                        "name": "ct0",
                        "value": self.ct0.strip(),
                        "domain": ".x.com",
                        "path": "/",
                        "secure": True,
                    }
                )
            return items
        return []


class ScraperCredentialResponse(BaseModel):
    """Non-secret status summary for a scraper authentication provider (`ING-04`)."""

    provider: ScraperProvider
    status: CredentialStatusType
    status_detail: str | None = None
    cookie_count: int = 0
    last_verified_at: datetime | None = None
    updated_at: datetime | None = None

    @classmethod
    def from_record(cls, record: ScraperCredentialRecord) -> ScraperCredentialResponse:
        return cls(
            provider=record.provider,
            status=record.status,
            status_detail=record.status_detail,
            cookie_count=record.cookie_count,
            last_verified_at=record.last_verified_at,
            updated_at=record.updated_at,
        )


class ScraperCredentialListResponse(BaseModel):
    """Configured and unconfigured scraper auth provider summaries."""

    credentials: list[ScraperCredentialResponse]


class InteractiveXLoginRequest(BaseModel):
    """Optional configuration for launching the local Chromium X sign-in window."""

    timeout_seconds: float = Field(default=180.0, ge=10.0, le=600.0)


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
    queued_count: int = 0
    processed_count: int = 0
    progress_stage: str | None = None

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
            queued_count=record.queued_count,
            processed_count=record.processed_count,
            progress_stage=record.progress_stage,
        )


class SyncRunEnvelope(BaseModel):
    """Response payload for triggering a manual sync."""

    run: SyncRunResponse
    already_running: bool = False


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
        canonical_url = item.get("canonical_url") or item.get("url")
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
    metadata: dict[str, object] = Field(default_factory=dict)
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
            metadata=dict(record.metadata_json),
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
            metadata=dict(record.metadata_json),
            published_at=record.published_at,
            fetched_at=record.fetched_at,
            raw_content=record.raw_content,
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
