"""Domain ports, persistence records, and adapter contracts owned by the `jobs` module."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Protocol
from uuid import UUID

from app.modules.jobs.domain import (
    EmploymentType,
    JobPostingStatus,
    JobSyncStatus,
    JobSyncTriggerType,
    RoleCategory,
    SalaryInterval,
    SeniorityLevel,
    WorkMode,
)

JobPostingSort = Literal["newest", "salary_desc"]


@dataclass(frozen=True)
class JobWatchRecord:
    """Persisted Job Watch record scoped by `owner_id`."""

    id: UUID
    owner_id: UUID
    name: str
    keywords: tuple[str, ...]
    location: str | None
    country: str
    include_remote: bool
    enabled_boards: tuple[str, ...]
    ats_urls: tuple[str, ...]
    results_per_board: int
    max_age_days: int
    is_enabled: bool
    last_scanned_at: datetime | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class NewJobWatchData:
    """Validated input for creating a Job Watch."""

    name: str
    keywords: tuple[str, ...]
    location: str | None
    country: str
    include_remote: bool
    enabled_boards: tuple[str, ...]
    ats_urls: tuple[str, ...]
    results_per_board: int = 25
    max_age_days: int = 21
    is_enabled: bool = True


@dataclass(frozen=True)
class UpdateJobWatchData:
    """Validated partial update input for an existing Job Watch."""

    name: str | None = None
    keywords: tuple[str, ...] | None = None
    location: str | None = None
    clear_location: bool = False
    country: str | None = None
    include_remote: bool | None = None
    enabled_boards: tuple[str, ...] | None = None
    ats_urls: tuple[str, ...] | None = None
    results_per_board: int | None = None
    max_age_days: int | None = None
    is_enabled: bool | None = None


@dataclass(frozen=True)
class RawJobCandidate:
    """Normalized raw candidate emitted by any `JobSourceAdapter` before labeling."""

    board: str
    external_id: str | None
    apply_url: str
    title: str
    company: str
    location_raw: str | None = None
    country: str | None = None
    city: str | None = None
    description_raw: str = ""
    posted_at: datetime | None = None
    expires_at: datetime | None = None
    salary_raw: str | None = None
    salary_min_amount: float | int | None = None
    salary_max_amount: float | int | None = None
    salary_currency: str | None = None
    salary_interval: str | None = None
    source_tags: tuple[str, ...] = ()
    native_role_category: str | None = None
    native_work_mode: str | None = None
    native_seniority: str | None = None
    native_employment_type: str | None = None
    is_remote: bool | None = None
    ats_board_url: str | None = None
    raw_metadata: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class BoardFetchResult:
    """Per-board fetch outcome including optional full-ATS scan completion signals."""

    board: str
    candidates: tuple[RawJobCandidate, ...] = ()
    board_scan_complete: bool = False
    completed_ats_urls: tuple[str, ...] = ()
    error: str | None = None


class JobSourceAdapter(Protocol):
    """Ingestion port implemented by JobSpy, ATS, and Vietnam native board adapters."""

    @property
    def board_name(self) -> str: ...

    async def fetch(
        self,
        *,
        watch: JobWatchRecord,
        results_limit: int,
    ) -> BoardFetchResult: ...


@dataclass(frozen=True)
class UpsertJobPostingData:
    """Classified, deduplicated, and sanitized Job Posting ready for persistence."""

    primary_board: str
    external_id: str | None
    apply_url: str
    canonical_url_hash: str
    dedup_fingerprint: str
    title: str
    company: str
    company_normalized: str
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
    description_clean: str
    seen_sources: tuple[dict[str, object], ...]
    raw_metadata_json: dict[str, object]
    expires_at: datetime | None
    posted_at: datetime | None
    fetched_at: datetime


@dataclass(frozen=True)
class JobPostingRecord:
    """Persisted Job Posting DTO scoped by `owner_id`."""

    id: UUID
    owner_id: UUID
    primary_board: str
    external_id: str | None
    apply_url: str
    canonical_url_hash: str
    dedup_fingerprint: str
    title: str
    company: str
    company_normalized: str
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
    description_clean: str
    seen_sources: tuple[dict[str, object], ...]
    raw_metadata_json: dict[str, object]
    status: JobPostingStatus
    is_expired: bool
    expires_at: datetime | None
    posted_at: datetime | None
    first_seen_at: datetime
    last_seen_at: datetime
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class PersistJobPostingsResult:
    """Counters emitted by cross-source upsert/deduplication."""

    inserted_count: int
    updated_count: int
    deduped_count: int


@dataclass(frozen=True)
class PruneExpiredPostingsResult:
    """Counters emitted by end-of-sync deadline pruning (`ADR-0005`)."""

    deleted_count: int
    marked_expired_count: int

    @property
    def total_count(self) -> int:
        return self.deleted_count + self.marked_expired_count


@dataclass(frozen=True)
class JobSyncRunRecord:
    """Persisted Job Scout scan execution run scoped by `owner_id`."""

    id: UUID
    owner_id: UUID
    trigger_type: JobSyncTriggerType
    status: JobSyncStatus
    boards_total: int
    boards_completed: int
    fetched_count: int
    inserted_count: int
    updated_count: int
    deduped_count: int
    pruned_count: int
    board_results_json: dict[str, object]
    started_at: datetime
    finished_at: datetime | None
    error_summary: str | None


@dataclass(frozen=True)
class JobSyncAcquisition:
    """Result of acquiring the per-owner active Job Scout scan lock."""

    run: JobSyncRunRecord
    acquired: bool


@dataclass(frozen=True)
class JobSyncExecutionResult:
    """Outcome returned by `JobsService.trigger_sync`."""

    run: JobSyncRunRecord
    already_running: bool = False


@dataclass(frozen=True)
class JobPostingFilters:
    """Query filters for listing or searching Job Postings."""

    status: JobPostingStatus | None = None
    include_expired: bool = False
    role_category: RoleCategory | None = None
    work_mode: WorkMode | None = None
    seniority: SeniorityLevel | None = None
    board: str | None = None
    label: str | None = None
    skill: str | None = None
    salary_disclosed: bool = False
    query: str | None = None
    sort: JobPostingSort = "newest"


@dataclass(frozen=True)
class JobFacetCount:
    """Single facet option and matching posting count."""

    value: str
    count: int


@dataclass(frozen=True)
class JobPostingFacets:
    """Owner-scoped facet counts for Job Postings filtering."""

    role_categories: tuple[JobFacetCount, ...]
    work_modes: tuple[JobFacetCount, ...]
    seniorities: tuple[JobFacetCount, ...]
    boards: tuple[JobFacetCount, ...]
    top_labels: tuple[JobFacetCount, ...]
    top_skills: tuple[JobFacetCount, ...]


class JobEnricher(Protocol):
    """Additive enrichment port (no-op in Phase 3; Phase 4 attaches LLM/CV matching)."""

    async def enrich(self, posting: UpsertJobPostingData) -> UpsertJobPostingData: ...


class NoOpJobEnricher:
    """Phase 3 deterministic enricher pass returning postings unchanged."""

    async def enrich(self, posting: UpsertJobPostingData) -> UpsertJobPostingData:
        return posting


class JobsRepository(Protocol):
    """Persistence port owning `job_watches`, `job_postings`, and `job_sync_runs`."""

    async def list_watches(self, *, owner_id: UUID) -> list[JobWatchRecord]: ...

    async def get_watch(self, *, owner_id: UUID, watch_id: UUID) -> JobWatchRecord | None: ...

    async def create_watch(self, *, owner_id: UUID, data: NewJobWatchData) -> JobWatchRecord: ...

    async def update_watch(
        self,
        *,
        owner_id: UUID,
        watch_id: UUID,
        data: UpdateJobWatchData,
    ) -> JobWatchRecord | None: ...

    async def delete_watch(self, *, owner_id: UUID, watch_id: UUID) -> bool: ...

    async def mark_watch_scanned(
        self, *, owner_id: UUID, watch_id: UUID, scanned_at: datetime
    ) -> None: ...

    def sync_execution_lock(
        self,
        *,
        owner_id: UUID,
        trigger_type: JobSyncTriggerType,
        boards_total: int,
        stale_after_seconds: float,
    ) -> AbstractAsyncContextManager[JobSyncAcquisition]: ...

    async def update_sync_run_progress(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        boards_total: int,
        boards_completed: int,
        fetched_count: int,
        inserted_count: int,
        updated_count: int,
        deduped_count: int,
        pruned_count: int,
        board_results_json: dict[str, object],
    ) -> JobSyncRunRecord: ...

    async def complete_sync_run(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        status: Literal["completed", "partial"],
        boards_total: int,
        boards_completed: int,
        fetched_count: int,
        inserted_count: int,
        updated_count: int,
        deduped_count: int,
        pruned_count: int,
        board_results_json: dict[str, object],
        error_summary: str | None = None,
    ) -> JobSyncRunRecord: ...

    async def fail_sync_run(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        error_summary: str,
        boards_total: int,
        boards_completed: int,
        fetched_count: int,
        inserted_count: int,
        updated_count: int,
        deduped_count: int,
        pruned_count: int,
        board_results_json: dict[str, object],
    ) -> JobSyncRunRecord: ...

    async def get_latest_sync_run(self, *, owner_id: UUID) -> JobSyncRunRecord | None: ...

    async def upsert_job_postings(
        self,
        *,
        owner_id: UUID,
        postings: Sequence[UpsertJobPostingData],
        dedup_window_days: int,
        max_age_days: int | None = None,
    ) -> PersistJobPostingsResult: ...

    async def prune_expired_postings(
        self,
        *,
        owner_id: UUID,
        now: datetime,
        max_age_days: int,
        completed_ats_urls: Sequence[str],
        seen_ats_url_hashes: Mapping[str, frozenset[str] | set[str]],
    ) -> PruneExpiredPostingsResult: ...

    async def list_job_postings(
        self,
        *,
        owner_id: UUID,
        filters: JobPostingFilters,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[JobPostingRecord], int]: ...

    async def get_job_posting_facets(
        self,
        *,
        owner_id: UUID,
        status: JobPostingStatus | None = None,
        include_expired: bool = False,
    ) -> JobPostingFacets: ...

    async def get_job_posting(
        self, *, owner_id: UUID, posting_id: UUID
    ) -> JobPostingRecord | None: ...

    async def update_job_posting_status(
        self,
        *,
        owner_id: UUID,
        posting_id: UUID,
        status: JobPostingStatus,
    ) -> JobPostingRecord | None: ...

    async def delete_job_posting(self, *, owner_id: UUID, posting_id: UUID) -> bool: ...
