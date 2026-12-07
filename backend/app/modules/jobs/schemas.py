"""Pydantic HTTP request and response DTOs for the `jobs` module."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.modules.jobs.domain import (
    BoardDefinition,
    EmploymentType,
    JobPostingStatus,
    JobSyncStatus,
    JobSyncTriggerType,
    OnboardingRolePreset,
    RoleCategory,
    SalaryInterval,
    SeniorityLevel,
    StarterAtsPreset,
    WorkMode,
)
from app.modules.jobs.ports import (
    JobFacetCount,
    JobPostingFacets,
    JobPostingRecord,
    JobSyncRunRecord,
    JobWatchRecord,
)
from app.modules.jobs.service import JobsBoardsMetadata


class BoardDefinitionResponse(BaseModel):
    """Supported Job Board metadata item."""

    id: str
    name: str
    track: Literal["jobspy", "ats", "vietnam_native"]
    region: str
    is_available: bool
    enabled_by_default: bool
    description: str

    @classmethod
    def from_domain(cls, board: BoardDefinition) -> BoardDefinitionResponse:
        return cls(
            id=board.id,
            name=board.name,
            track=board.track,
            region=board.region,
            is_available=board.is_available,
            enabled_by_default=board.enabled_by_default,
            description=board.description,
        )


class OnboardingRolePresetResponse(BaseModel):
    """Starter target role preset."""

    id: RoleCategory
    label: str
    keywords: list[str]

    @classmethod
    def from_domain(cls, preset: OnboardingRolePreset) -> OnboardingRolePresetResponse:
        return cls(
            id=preset.id,
            label=preset.label,
            keywords=list(preset.keywords),
        )


class StarterAtsPresetResponse(BaseModel):
    """Curated AI/Tech company ATS board preset."""

    id: str
    company: str
    provider: Literal["greenhouse", "lever", "ashby", "workday", "workable"]
    ats_url: str

    @classmethod
    def from_domain(cls, preset: StarterAtsPreset) -> StarterAtsPresetResponse:
        return cls(
            id=preset.id,
            company=preset.company,
            provider=preset.provider,
            ats_url=preset.ats_url,
        )


class JobsBoardsMetadataResponse(BaseModel):
    """Response payload for `GET /api/v1/jobs/boards`."""

    boards: list[BoardDefinitionResponse]
    role_presets: list[OnboardingRolePresetResponse]
    ats_presets: list[StarterAtsPresetResponse]

    @classmethod
    def from_metadata(cls, meta: JobsBoardsMetadata) -> JobsBoardsMetadataResponse:
        return cls(
            boards=[BoardDefinitionResponse.from_domain(b) for b in meta.boards],
            role_presets=[OnboardingRolePresetResponse.from_domain(r) for r in meta.role_presets],
            ats_presets=[StarterAtsPresetResponse.from_domain(a) for a in meta.ats_presets],
        )


class CreateJobWatchRequest(BaseModel):
    """Request payload for `POST /api/v1/jobs/watches`."""

    name: str = Field(min_length=1, max_length=120)
    keywords: list[str] = Field(default_factory=list, max_length=15)
    location: str | None = Field(default=None, max_length=120)
    country: str = Field(default="Vietnam", max_length=64)
    include_remote: bool = True
    enabled_boards: list[str] | None = Field(default=None, max_length=20)
    ats_urls: list[str] = Field(default_factory=list, max_length=50)
    results_per_board: int = Field(default=25, ge=1, le=100)
    max_age_days: int | None = Field(default=None, ge=1, le=365)
    is_enabled: bool = True


class UpdateJobWatchRequest(BaseModel):
    """Partial update payload for `PATCH /api/v1/jobs/watches/{watch_id}`."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    keywords: list[str] | None = Field(default=None, max_length=15)
    location: str | None = Field(default=None, max_length=120)
    country: str | None = Field(default=None, min_length=1, max_length=64)
    include_remote: bool | None = None
    enabled_boards: list[str] | None = Field(default=None, max_length=20)
    ats_urls: list[str] | None = Field(default=None, max_length=50)
    results_per_board: int | None = Field(default=None, ge=1, le=100)
    max_age_days: int | None = Field(default=None, ge=1, le=365)
    is_enabled: bool | None = None


def _default_work_modes() -> list[WorkMode]:
    return ["remote", "hybrid"]


class JobsOnboardingRequest(BaseModel):
    """1-click onboarding payload for `POST /api/v1/jobs/watches/onboarding`."""

    roles: list[RoleCategory] = Field(min_length=1, max_length=3)
    work_modes: list[WorkMode] = Field(default_factory=_default_work_modes, max_length=4)
    cities: list[str] = Field(default_factory=list, max_length=10)
    include_starter_ats: bool = False
    background: bool = False


class JobWatchResponse(BaseModel):
    """Serialized Job Watch item."""

    id: UUID
    name: str
    keywords: list[str]
    location: str | None
    country: str
    include_remote: bool
    enabled_boards: list[str]
    ats_urls: list[str]
    results_per_board: int
    max_age_days: int
    is_enabled: bool
    last_scanned_at: datetime | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, record: JobWatchRecord) -> JobWatchResponse:
        return cls(
            id=record.id,
            name=record.name,
            keywords=list(record.keywords),
            location=record.location,
            country=record.country,
            include_remote=record.include_remote,
            enabled_boards=list(record.enabled_boards),
            ats_urls=list(record.ats_urls),
            results_per_board=record.results_per_board,
            max_age_days=record.max_age_days,
            is_enabled=record.is_enabled,
            last_scanned_at=record.last_scanned_at,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


class JobWatchListResponse(BaseModel):
    """Response payload for `GET /api/v1/jobs/watches`."""

    watches: list[JobWatchResponse]


class JobSyncTriggerRequest(BaseModel):
    """Optional request payload for `POST /api/v1/jobs/sync`."""

    watch_id: UUID | None = None
    background: bool = False


class JobSyncRunResponse(BaseModel):
    """Serialized Job Scout scan run status and per-board metrics."""

    id: UUID
    trigger_type: JobSyncTriggerType
    status: JobSyncStatus
    boards_total: int
    boards_completed: int
    fetched_count: int
    inserted_count: int
    updated_count: int
    deduped_count: int
    pruned_count: int
    board_results: dict[str, object]
    started_at: datetime
    finished_at: datetime | None
    error_summary: str | None

    @classmethod
    def from_record(cls, record: JobSyncRunRecord) -> JobSyncRunResponse:
        return cls(
            id=record.id,
            trigger_type=record.trigger_type,
            status=record.status,
            boards_total=record.boards_total,
            boards_completed=record.boards_completed,
            fetched_count=record.fetched_count,
            inserted_count=record.inserted_count,
            updated_count=record.updated_count,
            deduped_count=record.deduped_count,
            pruned_count=record.pruned_count,
            board_results=dict(record.board_results_json),
            started_at=record.started_at,
            finished_at=record.finished_at,
            error_summary=record.error_summary,
        )


class JobSyncRunEnvelope(BaseModel):
    """Response envelope for `POST /api/v1/jobs/sync`."""

    run: JobSyncRunResponse
    already_running: bool = False


class LatestJobSyncRunEnvelope(BaseModel):
    """Response envelope for `GET /api/v1/jobs/sync/latest`."""

    run: JobSyncRunResponse | None


class JobsOnboardingResponse(BaseModel):
    """Response payload for `POST /api/v1/jobs/watches/onboarding`."""

    watches: list[JobWatchResponse]
    sync: JobSyncRunEnvelope


class JobPostingItemResponse(BaseModel):
    """Serialized Job Posting item for the card feed."""

    id: UUID
    primary_board: str
    external_id: str | None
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
    source_tags: list[str]
    labels: list[str]
    skills: list[str]
    description_clean: str
    seen_sources: list[dict[str, object]]
    status: JobPostingStatus
    is_expired: bool
    expires_at: datetime | None
    posted_at: datetime | None
    first_seen_at: datetime
    last_seen_at: datetime

    @classmethod
    def from_record(cls, record: JobPostingRecord) -> JobPostingItemResponse:
        return cls(
            id=record.id,
            primary_board=record.primary_board,
            external_id=record.external_id,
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
            source_tags=list(record.source_tags),
            labels=list(record.labels),
            skills=list(record.skills),
            description_clean=record.description_clean,
            seen_sources=[dict(entry) for entry in record.seen_sources],
            status=record.status,
            is_expired=record.is_expired,
            expires_at=record.expires_at,
            posted_at=record.posted_at,
            first_seen_at=record.first_seen_at,
            last_seen_at=record.last_seen_at,
        )


class JobPostingListResponse(BaseModel):
    """Paginated response payload for `GET /api/v1/jobs/postings`."""

    postings: list[JobPostingItemResponse]
    total: int
    limit: int
    offset: int


class JobFacetCountResponse(BaseModel):
    """Single facet value and matching posting count."""

    value: str
    count: int

    @classmethod
    def from_record(cls, record: JobFacetCount) -> JobFacetCountResponse:
        return cls(value=record.value, count=record.count)


class JobPostingFacetsResponse(BaseModel):
    """Owner-scoped facet counts response for `GET /api/v1/jobs/postings/facets`."""

    role_categories: list[JobFacetCountResponse]
    work_modes: list[JobFacetCountResponse]
    seniorities: list[JobFacetCountResponse]
    boards: list[JobFacetCountResponse]
    top_labels: list[JobFacetCountResponse]
    top_skills: list[JobFacetCountResponse]

    @classmethod
    def from_record(cls, record: JobPostingFacets) -> JobPostingFacetsResponse:
        return cls(
            role_categories=[
                JobFacetCountResponse.from_record(item) for item in record.role_categories
            ],
            work_modes=[JobFacetCountResponse.from_record(item) for item in record.work_modes],
            seniorities=[JobFacetCountResponse.from_record(item) for item in record.seniorities],
            boards=[JobFacetCountResponse.from_record(item) for item in record.boards],
            top_labels=[JobFacetCountResponse.from_record(item) for item in record.top_labels],
            top_skills=[JobFacetCountResponse.from_record(item) for item in record.top_skills],
        )


class UpdateJobPostingStatusRequest(BaseModel):
    """Request payload for `PATCH /api/v1/jobs/postings/{posting_id}/status`."""

    status: JobPostingStatus
