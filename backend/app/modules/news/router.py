"""Authenticated HTTP endpoints for AI News ingestion and Daily Brief retrieval."""

from __future__ import annotations

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from app.bootstrap import get_news_service
from app.core.actor import ActorContext
from app.core.auth import get_verified_actor
from app.modules.news.schemas import (
    ArticleDetailResponse,
    ArticleSummaryResponse,
    CreateSourceRequest,
    DailyBriefResponse,
    LatestSyncRunEnvelope,
    SourceListResponse,
    SourceResponse,
    SyncRunEnvelope,
    SyncRunResponse,
    UpdateSourceRequest,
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


@router.get("/brief", response_model=DailyBriefResponse)
async def get_daily_brief(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
    brief_date: Annotated[date | None, Query(alias="date")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DailyBriefResponse:
    """Return ranked curated Articles for the requested calendar day in Owner timezone."""
    resolved_date, tz_name, articles, total = await service.get_daily_brief(
        actor=actor,
        brief_date=brief_date,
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


@router.get("/sources", response_model=SourceListResponse)
async def list_sources(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
) -> SourceListResponse:
    """List all configured AI News Sources."""
    sources = await service.list_sources(actor=actor)
    items = [SourceResponse.from_record(item) for item in sources]
    return SourceListResponse(sources=items, total=len(items))


@router.post(
    "/sources",
    response_model=SourceResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_source(
    payload: CreateSourceRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
) -> SourceResponse:
    """Register a custom RSS Source after strict outbound SSRF validation."""
    created = await service.create_source(
        actor=actor,
        name=payload.name,
        url=payload.url,
        category=payload.category,
        source_type=payload.source_type,
        is_enabled=payload.is_enabled,
    )
    return SourceResponse.from_record(created)


@router.patch("/sources/{source_id}", response_model=SourceResponse)
async def update_source(
    source_id: UUID,
    payload: UpdateSourceRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
) -> SourceResponse:
    """Enable/disable or edit an existing AI News Source."""
    updated = await service.update_source(
        actor=actor,
        source_id=source_id,
        name=payload.name,
        url=payload.url,
        category=payload.category,
        is_enabled=payload.is_enabled,
    )
    return SourceResponse.from_record(updated)


@router.delete("/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_source(
    source_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
) -> Response:
    """Delete a configured AI News Source."""
    await service.delete_source(actor=actor, source_id=source_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
