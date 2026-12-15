"""Stable cross-feature facade and DTO exports exposed by the `jobs` module."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.core.actor import ActorContext
from app.modules.jobs.domain import (
    EmploymentType,
    JobPostingStatus,
    SalaryInterval,
    SeniorityLevel,
)
from app.modules.jobs.domain import (
    RoleCategory as RoleCategory,
)
from app.modules.jobs.domain import (
    WorkMode as WorkMode,
)
from app.modules.jobs.errors import JobPostingNotFoundError as JobPostingNotFoundError
from app.modules.jobs.ports import JobPostingFilters, JobPostingRecord
from app.modules.jobs.service import JobsService


@dataclass(frozen=True)
class JobPostingSummaryDTO:
    """Public Job Posting summary DTO safe for cross-module readers and Phase 4 AI tools."""

    id: UUID
    primary_board: str
    apply_url: str
    title: str
    company: str
    location_raw: str | None
    country: str | None
    city: str | None
    role_category: RoleCategory
    work_mode: WorkMode
    seniority: SeniorityLevel
    employment_type: EmploymentType
    salary_min: int | None
    salary_max: int | None
    salary_currency: str | None
    salary_interval: SalaryInterval | None
    salary_raw: str | None
    source_tags: tuple[str, ...]
    labels: tuple[str, ...]
    skills: tuple[str, ...]
    status: JobPostingStatus
    is_expired: bool
    expires_at: datetime | None
    posted_at: datetime | None


@dataclass(frozen=True)
class JobPostingDetailDTO(JobPostingSummaryDTO):
    """Full sanitized Job Posting DTO including `description_clean` and `seen_sources`."""

    description_clean: str = ""
    seen_sources: tuple[dict[str, object], ...] = ()


class JobsFacade(Protocol):
    """Cross-module contract enforcing `ActorContext` at all callers (`ARC-04`)."""

    async def search_jobs(
        self,
        *,
        actor: ActorContext,
        query: str = "",
        role_category: RoleCategory | None = None,
        work_mode: WorkMode | None = None,
        limit: int = 10,
    ) -> list[JobPostingSummaryDTO]: ...

    async def get_job_detail(
        self, *, actor: ActorContext, posting_id: UUID
    ) -> JobPostingDetailDTO | None: ...

    async def bookmark_job(
        self, *, actor: ActorContext, posting_id: UUID
    ) -> JobPostingSummaryDTO: ...


def _to_summary_dto(record: JobPostingRecord) -> JobPostingSummaryDTO:
    return JobPostingSummaryDTO(
        id=record.id,
        primary_board=record.primary_board,
        apply_url=record.apply_url,
        title=record.title,
        company=record.company,
        location_raw=record.location_raw,
        country=record.country,
        city=record.city,
        role_category=record.role_category,
        work_mode=record.work_mode,
        seniority=record.seniority,
        employment_type=record.employment_type,
        salary_min=record.salary_min,
        salary_max=record.salary_max,
        salary_currency=record.salary_currency,
        salary_interval=record.salary_interval,
        salary_raw=record.salary_raw,
        source_tags=record.source_tags,
        labels=record.labels,
        skills=record.skills,
        status=record.status,
        is_expired=record.is_expired,
        expires_at=record.expires_at,
        posted_at=record.posted_at,
    )


def _to_detail_dto(record: JobPostingRecord) -> JobPostingDetailDTO:
    return JobPostingDetailDTO(
        id=record.id,
        primary_board=record.primary_board,
        apply_url=record.apply_url,
        title=record.title,
        company=record.company,
        location_raw=record.location_raw,
        country=record.country,
        city=record.city,
        role_category=record.role_category,
        work_mode=record.work_mode,
        seniority=record.seniority,
        employment_type=record.employment_type,
        salary_min=record.salary_min,
        salary_max=record.salary_max,
        salary_currency=record.salary_currency,
        salary_interval=record.salary_interval,
        salary_raw=record.salary_raw,
        source_tags=record.source_tags,
        labels=record.labels,
        skills=record.skills,
        status=record.status,
        is_expired=record.is_expired,
        expires_at=record.expires_at,
        posted_at=record.posted_at,
        description_clean=record.description_clean,
        seen_sources=record.seen_sources,
    )


class JobsPublicFacade:
    """Stable adapter delegating cross-feature Job Scout calls to `JobsService`."""

    def __init__(self, service: JobsService) -> None:
        self._service = service

    async def search_jobs(
        self,
        *,
        actor: ActorContext,
        query: str = "",
        role_category: RoleCategory | None = None,
        work_mode: WorkMode | None = None,
        limit: int = 10,
    ) -> list[JobPostingSummaryDTO]:
        bounded_limit = max(1, min(limit, 100))
        records, _ = await self._service.list_postings(
            actor=actor,
            filters=JobPostingFilters(
                query=query.strip() or None,
                role_category=role_category,
                work_mode=work_mode,
            ),
            limit=bounded_limit,
            offset=0,
        )
        return [_to_summary_dto(item) for item in records]

    async def get_job_detail(
        self, *, actor: ActorContext, posting_id: UUID
    ) -> JobPostingDetailDTO | None:
        try:
            record = await self._service.get_posting(actor=actor, posting_id=posting_id)
        except JobPostingNotFoundError:
            return None
        return _to_detail_dto(record)

    async def bookmark_job(self, *, actor: ActorContext, posting_id: UUID) -> JobPostingSummaryDTO:
        updated = await self._service.update_posting_status(
            actor=actor,
            posting_id=posting_id,
            status="saved",
        )
        return _to_summary_dto(updated)
