"""Authenticated HTTP endpoints for AI News ingestion and Daily Brief retrieval."""

from __future__ import annotations

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Response, status

from app.bootstrap import get_news_service
from app.core.actor import ActorContext
from app.core.auth import get_verified_actor
from app.modules.news.ports import ScraperProvider, SourceType
from app.modules.news.schemas import (
    ArticleDetailResponse,
    ArticleSummaryResponse,
    BriefDateBucketResponse,
    BriefDatesResponse,
    BriefFacetsResponse,
    CreateSourceRequest,
    DailyBriefResponse,
    InteractiveXLoginRequest,
    LatestSyncRunEnvelope,
    ScraperCredentialListResponse,
    ScraperCredentialResponse,
    SourceListResponse,
    SourceResponse,
    SyncRunEnvelope,
    SyncRunResponse,
    SyncTriggerRequest,
    UpdateSourceRequest,
    UpsertScraperCredentialRequest,
)
from app.modules.news.service import NewsService

router = APIRouter(prefix="/news", tags=["news"])


@router.post("/sync", response_model=SyncRunEnvelope)
async def trigger_manual_sync(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
    payload: Annotated[SyncTriggerRequest | None, Body()] = None,
    background: Annotated[bool, Query()] = False,
) -> SyncRunEnvelope:
    """Trigger immediate or background ingestion and AI curation across enabled AI Sources."""
    if background or (payload is not None and payload.background):
        result = await service.start_background_sync(actor=actor, trigger_type="manual")
    else:
        result = await service.sync_sources(actor=actor, trigger_type="manual")
    return SyncRunEnvelope(
        run=SyncRunResponse.from_record(result.run),
        already_running=result.already_running,
    )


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


@router.get("/scraper-credentials", response_model=ScraperCredentialListResponse)
async def list_scraper_credentials(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
) -> ScraperCredentialListResponse:
    """Return non-secret status for authenticated scraper providers (`ING-04`)."""
    records = await service.list_scraper_credentials(actor=actor)
    return ScraperCredentialListResponse(
        credentials=[ScraperCredentialResponse.from_record(item) for item in records]
    )


@router.put("/scraper-credentials/{provider}", response_model=ScraperCredentialResponse)
async def save_scraper_credentials(
    provider: ScraperProvider,
    payload: UpsertScraperCredentialRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
) -> ScraperCredentialResponse:
    """Encrypt and store session cookies for the specified scraper provider."""
    saved = await service.save_scraper_credentials(
        actor=actor,
        provider=provider,
        cookies=payload.to_cookie_dicts(provider),
    )
    return ScraperCredentialResponse.from_record(saved)


@router.delete("/scraper-credentials/{provider}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_scraper_credentials(
    provider: ScraperProvider,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
) -> Response:
    """Remove stored session cookies for the specified scraper provider."""
    await service.delete_scraper_credentials(actor=actor, provider=provider)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/scraper-credentials/x/interactive-login", response_model=ScraperCredentialResponse)
async def start_interactive_x_login(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[NewsService, Depends(get_news_service)],
    payload: Annotated[InteractiveXLoginRequest | None, Body()] = None,
) -> ScraperCredentialResponse:
    """Open local Chromium to sign into X and persist encrypted auth cookies."""
    timeout = payload.timeout_seconds if payload is not None else 180.0
    saved = await service.start_interactive_x_login(actor=actor, timeout_seconds=timeout)
    return ScraperCredentialResponse.from_record(saved)
