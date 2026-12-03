"""Authenticated HTTP endpoints for AI News ingestion and Daily Brief retrieval."""

from __future__ import annotations

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.bootstrap import get_news_service
from app.core.actor import ActorContext
from app.core.auth import get_verified_actor
from app.modules.news.ports import SourceType
from app.modules.news.schemas import (
    ArticleDetailResponse,
    ArticleSummaryResponse,
    BriefDateBucketResponse,
    BriefDatesResponse,
    BriefFacetsResponse,
    DailyBriefResponse,
    LatestSyncRunEnvelope,
    SyncRunEnvelope,
    SyncRunResponse,
)
from app.modules.news.service import NewsService

router = APIRouter(prefix="/news", tags=["news"])


@router.post("/sync", response_model=SyncRunEnvelope)
async def trigger_manual_sync(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
) -> SyncRunEnvelope:
    """Trigger immediate ingestion and AI curation across enabled AI Sources."""
    run = await service.sync_sources(actor=actor, trigger_type="manual")
    return SyncRunEnvelope(run=SyncRunResponse.from_record(run))


@router.get("/sync/latest", response_model=LatestSyncRunEnvelope)
async def get_latest_sync(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
) -> LatestSyncRunEnvelope:
    """Return the most recent ingestion sync run status."""
    run = await service.get_latest_sync_run(actor=actor)
    return LatestSyncRunEnvelope(run=SyncRunResponse.from_record(run) if run is not None else None)


@router.get("/brief/dates", response_model=BriefDatesResponse)
async def list_brief_dates(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
    tz: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    limit: Annotated[int, Query(ge=1, le=90)] = 30,
) -> BriefDatesResponse:
    """Return timezone-aware calendar day buckets with curated Article counts."""
    resolved_tz, buckets = await service.list_brief_dates(
        actor=actor,
        tz_name=tz,
        limit=limit,
    )
    return BriefDatesResponse(
        timezone=resolved_tz,
        dates=[BriefDateBucketResponse.from_record(bucket) for bucket in buckets],
    )


@router.get("/brief", response_model=DailyBriefResponse)
async def get_daily_brief(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
    brief_date: Annotated[date | None, Query(alias="date")] = None,
    tz: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    source_type: Annotated[SourceType | None, Query()] = None,
    category: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    source_id: Annotated[UUID | None, Query()] = None,
    tag: Annotated[str | None, Query(min_length=1, max_length=64)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> DailyBriefResponse:
    """Return ranked, filtered curated Articles for the requested window in Owner timezone."""
    resolved_date, tz_name, articles, total, facets = await service.get_daily_brief(
        actor=actor,
        brief_date=brief_date,
        tz_name=tz,
        source_type=source_type,
        category=category,
        source_id=source_id,
        tag=tag,
        query=q,
        limit=limit,
        offset=offset,
    )
    return DailyBriefResponse(
        date=resolved_date.isoformat(),
        timezone=tz_name,
        total=total,
        limit=limit,
        offset=offset,
        articles=[ArticleSummaryResponse.from_record(item) for item in articles],
        facets=BriefFacetsResponse.from_record(facets),
    )


@router.get("/articles/{article_id}", response_model=ArticleDetailResponse)
async def get_article_detail(
    article_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
) -> ArticleDetailResponse:
    """Return full sanitized detail and provenance for a curated Article."""
    article = await service.get_article_detail(actor=actor, article_id=article_id)
    return ArticleDetailResponse.from_detail_record(article)
