"""Authenticated HTTP endpoints for Job Scout watches, scans, and postings."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Response, status

from app.bootstrap import get_jobs_service
from app.core.actor import ActorContext
from app.core.auth import get_verified_actor
from app.modules.jobs.domain import JobPostingStatus, RoleCategory, SeniorityLevel, WorkMode
from app.modules.jobs.ports import JobPostingFilters, JobPostingSort
from app.modules.jobs.schemas import (
    CreateJobWatchRequest,
    JobPostingFacetsResponse,
    JobPostingItemResponse,
    JobPostingListResponse,
    JobsBoardsMetadataResponse,
    JobsOnboardingRequest,
    JobsOnboardingResponse,
    JobSyncRunEnvelope,
    JobSyncRunResponse,
    JobSyncTriggerRequest,
    JobWatchListResponse,
    JobWatchResponse,
    LatestJobSyncRunEnvelope,
    UpdateJobPostingStatusRequest,
    UpdateJobWatchRequest,
)
from app.modules.jobs.service import JobsService

router = APIRouter(prefix="/jobs", tags=["jobs"])


@router.get("/boards", response_model=JobsBoardsMetadataResponse)
async def list_job_boards(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
) -> JobsBoardsMetadataResponse:
    """Return supported Job Boards, onboarding role presets, and starter ATS presets."""
    metadata = await service.get_boards_metadata(actor=actor)
    return JobsBoardsMetadataResponse.from_metadata(metadata)


@router.get("/watches", response_model=JobWatchListResponse)
async def list_job_watches(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
) -> JobWatchListResponse:
    """List Job Watches configured by the verified Owner."""
    watches = await service.list_watches(actor=actor)
    return JobWatchListResponse(watches=[JobWatchResponse.from_record(item) for item in watches])


@router.post("/watches", response_model=JobWatchResponse)
async def create_job_watch(
    payload: CreateJobWatchRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
) -> JobWatchResponse:
    """Create a custom Job Watch after validating ATS URLs against SSRF policies."""
    created = await service.create_watch(
        actor=actor,
        name=payload.name,
        keywords=payload.keywords,
        location=payload.location,
        country=payload.country,
        include_remote=payload.include_remote,
        enabled_boards=payload.enabled_boards,
        ats_urls=payload.ats_urls,
        results_per_board=payload.results_per_board,
        max_age_days=payload.max_age_days,
        is_enabled=payload.is_enabled,
    )
    return JobWatchResponse.from_record(created)


@router.patch("/watches/{watch_id}", response_model=JobWatchResponse)
async def update_job_watch(
    watch_id: UUID,
    payload: UpdateJobWatchRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
) -> JobWatchResponse:
    """Update a Job Watch owned by the verified Actor after SSRF validation."""
    clear_location = "location" in payload.model_fields_set and (
        payload.location is None or not payload.location.strip()
    )
    updated = await service.update_watch(
        actor=actor,
        watch_id=watch_id,
        name=payload.name,
        keywords=payload.keywords,
        location=payload.location,
        clear_location=clear_location,
        country=payload.country,
        include_remote=payload.include_remote,
        enabled_boards=payload.enabled_boards,
        ats_urls=payload.ats_urls,
        results_per_board=payload.results_per_board,
        max_age_days=payload.max_age_days,
        is_enabled=payload.is_enabled,
    )
    return JobWatchResponse.from_record(updated)


@router.delete("/watches/{watch_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job_watch(
    watch_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
) -> Response:
    """Delete a Job Watch owned by the verified Actor."""
    await service.delete_watch(actor=actor, watch_id=watch_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/watches/onboarding", response_model=JobsOnboardingResponse)
async def onboard_job_watches(
    payload: JobsOnboardingRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
) -> JobsOnboardingResponse:
    """Create starter Job Watch from 1-click onboarding and launch initial scan."""
    watches, sync_result = await service.onboard_watches(
        actor=actor,
        roles=payload.roles,
        work_modes=payload.work_modes,
        cities=payload.cities,
        include_starter_ats=payload.include_starter_ats,
        background=payload.background,
    )
    return JobsOnboardingResponse(
        watches=[JobWatchResponse.from_record(item) for item in watches],
        sync=JobSyncRunEnvelope(
            run=JobSyncRunResponse.from_record(sync_result.run),
            already_running=sync_result.already_running,
        ),
    )


@router.post("/sync", response_model=JobSyncRunEnvelope)
async def trigger_jobs_sync(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
    payload: Annotated[JobSyncTriggerRequest | None, Body()] = None,
    background: Annotated[bool, Query()] = False,
) -> JobSyncRunEnvelope:
    """Trigger immediate or background Job Scout scan under per-Owner single-run lock."""
    watch_id = payload.watch_id if payload is not None else None
    run_background = background or (payload is not None and payload.background)
    result = await service.trigger_sync(
        actor=actor,
        watch_id=watch_id,
        trigger_type="manual",
        background=run_background,
    )
    return JobSyncRunEnvelope(
        run=JobSyncRunResponse.from_record(result.run),
        already_running=result.already_running,
    )


@router.get("/sync/latest", response_model=LatestJobSyncRunEnvelope)
async def get_latest_jobs_sync(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
) -> LatestJobSyncRunEnvelope:
    """Return the Owner's most recent Job Scout scan status and progress."""
    run = await service.get_latest_sync_run(actor=actor)
    return LatestJobSyncRunEnvelope(
        run=JobSyncRunResponse.from_record(run) if run is not None else None
    )


@router.get("/postings", response_model=JobPostingListResponse)
async def list_job_postings(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
    status: Annotated[JobPostingStatus | None, Query()] = None,
    include_expired: Annotated[bool, Query()] = False,
    role_category: Annotated[RoleCategory | None, Query()] = None,
    work_mode: Annotated[WorkMode | None, Query()] = None,
    seniority: Annotated[SeniorityLevel | None, Query()] = None,
    board: Annotated[str | None, Query(max_length=32)] = None,
    label: Annotated[str | None, Query(max_length=64)] = None,
    skill: Annotated[str | None, Query(max_length=64)] = None,
    salary_disclosed: Annotated[bool, Query()] = False,
    q: Annotated[str | None, Query(max_length=200)] = None,
    query: Annotated[str | None, Query(max_length=200)] = None,
    sort: Annotated[JobPostingSort, Query()] = "newest",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> JobPostingListResponse:
    """List normalized, deduplicated Job Postings for the verified Owner."""
    resolved_query = query if query is not None else q
    items, total = await service.list_postings(
        actor=actor,
        filters=JobPostingFilters(
            status=status,
            include_expired=include_expired,
            role_category=role_category,
            work_mode=work_mode,
            seniority=seniority,
            board=board,
            label=label,
            skill=skill,
            salary_disclosed=salary_disclosed,
            query=resolved_query,
            sort=sort,
        ),
        limit=limit,
        offset=offset,
    )
    return JobPostingListResponse(
        postings=[JobPostingItemResponse.from_record(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/postings/facets", response_model=JobPostingFacetsResponse)
async def get_job_posting_facets(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
    status: Annotated[JobPostingStatus | None, Query()] = None,
    include_expired: Annotated[bool, Query()] = False,
) -> JobPostingFacetsResponse:
    """Return Owner-scoped facet counts across Job Postings."""
    facets = await service.get_posting_facets(
        actor=actor,
        status=status,
        include_expired=include_expired,
    )
    return JobPostingFacetsResponse.from_record(facets)


@router.get("/postings/{posting_id}", response_model=JobPostingItemResponse)
async def get_job_posting_detail(
    posting_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
) -> JobPostingItemResponse:
    """Return a single sanitized Job Posting owned by the verified Actor."""
    record = await service.get_posting(actor=actor, posting_id=posting_id)
    return JobPostingItemResponse.from_record(record)


@router.patch("/postings/{posting_id}/status", response_model=JobPostingItemResponse)
async def update_job_posting_status(
    posting_id: UUID,
    payload: UpdateJobPostingStatusRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
) -> JobPostingItemResponse:
    """Update a Job Posting lifecycle status (`new`, `saved`, `applied`, `ignored`)."""
    updated = await service.update_posting_status(
        actor=actor,
        posting_id=posting_id,
        status=payload.status,
    )
    return JobPostingItemResponse.from_record(updated)


@router.delete("/postings/{posting_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_job_posting(
    posting_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[JobsService, Depends(get_jobs_service)],
) -> Response:
    """Permanently delete a Job Posting owned by the verified Actor."""
    await service.delete_posting(actor=actor, posting_id=posting_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
