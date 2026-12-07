"""PostgreSQL repository implementation for the `jobs` module."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Literal, cast
from uuid import UUID, uuid4

from sqlalchemy import (
    ColumnElement,
    Row,
    Select,
    delete,
    desc,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import InstrumentedAttribute

from app.core.errors import DatabaseUnavailableError, database_error_detail
from app.core.logging import log_event
from app.modules.jobs.domain import (
    EmploymentType,
    JobPostingStatus,
    JobSyncStatus,
    JobSyncTriggerType,
    RoleCategory,
    SalaryInterval,
    SeniorityLevel,
    WorkMode,
    canonicalize_job_url,
    compute_canonical_url_hash,
)
from app.modules.jobs.models import JobPostingModel, JobSyncRunModel, JobWatchModel
from app.modules.jobs.ports import (
    JobFacetCount,
    JobPostingFacets,
    JobPostingFilters,
    JobPostingRecord,
    JobSyncAcquisition,
    JobSyncRunRecord,
    JobWatchRecord,
    NewJobWatchData,
    PersistJobPostingsResult,
    PruneExpiredPostingsResult,
    UpdateJobWatchData,
    UpsertJobPostingData,
)

logger = logging.getLogger("omnibrief.jobs.repository")


def _job_sync_advisory_lock_key(owner_id: UUID) -> int:
    digest = hashlib.sha256(f"job_sync:{owner_id}".encode("ascii")).digest()[:8]
    return int.from_bytes(digest, byteorder="big", signed=True)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def merge_unique_strings(existing: Sequence[str], incoming: Sequence[str]) -> tuple[str, ...]:
    """Union string sequences preserving order and case-insensitive uniqueness."""
    seen: set[str] = set()
    merged: list[str] = []
    for item in (*existing, *incoming):
        cleaned = item.strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            merged.append(cleaned)
    return tuple(merged)


def merge_seen_sources(
    existing: Sequence[dict[str, object]],
    incoming: Sequence[dict[str, object]],
) -> tuple[dict[str, object], ...]:
    """Merge provenance entries by `(board, apply_url)`, keeping latest metadata."""
    merged: list[dict[str, object]] = []
    index_by_key: dict[tuple[str, str], int] = {}
    for entry in (*existing, *incoming):
        board = str(entry.get("board") or "")
        url = str(entry.get("apply_url") or "")
        key = (board, url)
        existing_idx = index_by_key.get(key)
        if existing_idx is None:
            index_by_key[key] = len(merged)
            merged.append(dict(entry))
        else:
            merged_entry = dict(merged[existing_idx])
            for field_key, field_val in entry.items():
                if field_val is not None:
                    merged_entry[field_key] = field_val
            merged[existing_idx] = merged_entry
    return tuple(merged)


def normalize_ats_board_url(raw_url: str) -> str:
    """Normalize an ATS board URL consistently across ingestion and deadline pruning."""
    trimmed = raw_url.strip()
    if not trimmed:
        return ""
    try:
        return canonicalize_job_url(trimmed)
    except ValueError:
        return trimmed.rstrip("/")


def _safe_url_hash(raw_url: str) -> str | None:
    try:
        return compute_canonical_url_hash(canonicalize_job_url(raw_url))
    except ValueError:
        return None


def is_missing_from_completed_ats(
    *,
    canonical_url_hash: str,
    apply_url: str,
    raw_metadata_json: Mapping[str, object],
    seen_sources: Sequence[Mapping[str, object]],
    completed_ats_urls: Collection[str],
    seen_ats_url_hashes: Mapping[str, Collection[str]],
) -> bool:
    """Return True when a posting's ATS board completed a full scan without seeing this role."""
    if not completed_ats_urls:
        return False

    linked_sources: list[tuple[str, str]] = []
    meta_ats_url = raw_metadata_json.get("ats_board_url")
    if isinstance(meta_ats_url, str) and meta_ats_url.strip():
        linked_sources.append((normalize_ats_board_url(meta_ats_url), apply_url))

    for entry in seen_sources:
        entry_ats_url = entry.get("ats_board_url")
        if isinstance(entry_ats_url, str) and entry_ats_url.strip():
            src_apply = entry.get("apply_url")
            linked_sources.append(
                (
                    normalize_ats_board_url(entry_ats_url),
                    str(src_apply) if isinstance(src_apply, str) and src_apply else apply_url,
                )
            )

    if not linked_sources:
        return False

    completed_set = {normalize_ats_board_url(u) for u in completed_ats_urls if u.strip()}
    for norm_ats_url, src_apply_url in linked_sources:
        if norm_ats_url not in completed_set:
            continue
        seen_hashes = seen_ats_url_hashes.get(norm_ats_url, ())
        candidate_hashes = {canonical_url_hash}
        for url_candidate in (apply_url, src_apply_url):
            hashed = _safe_url_hash(url_candidate)
            if hashed is not None:
                candidate_hashes.add(hashed)
        if not any(h in seen_hashes for h in candidate_hashes):
            return True

    return False


def _prefer_apply_url(
    current_board: str,
    current_url: str,
    incoming_board: str,
    incoming_url: str,
) -> tuple[str, str]:
    """Prefer direct ATS application URLs over aggregator links (`ADR-0006`)."""
    if incoming_board == "ats" and current_board != "ats":
        return incoming_board, incoming_url
    return current_board, current_url


def _to_watch_record(row: JobWatchModel) -> JobWatchRecord:
    return JobWatchRecord(
        id=row.id,
        owner_id=row.owner_id,
        name=row.name,
        keywords=tuple(row.keywords or ()),
        location=row.location,
        country=row.country,
        include_remote=row.include_remote,
        enabled_boards=tuple(row.enabled_boards or ()),
        ats_urls=tuple(row.ats_urls or ()),
        results_per_board=row.results_per_board,
        max_age_days=row.max_age_days,
        is_enabled=row.is_enabled,
        last_scanned_at=row.last_scanned_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_posting_record(row: JobPostingModel) -> JobPostingRecord:
    return JobPostingRecord(
        id=row.id,
        owner_id=row.owner_id,
        primary_board=row.primary_board,
        external_id=row.external_id,
        apply_url=row.apply_url,
        canonical_url_hash=row.canonical_url_hash,
        dedup_fingerprint=row.dedup_fingerprint,
        title=row.title,
        company=row.company,
        company_normalized=row.company_normalized,
        location_raw=row.location_raw,
        country=row.country,
        city=row.city,
        role_category=cast(RoleCategory, row.role_category),
        work_mode=cast(WorkMode, row.work_mode),
        seniority=cast(SeniorityLevel, row.seniority),
        employment_type=cast(EmploymentType, row.employment_type),
        salary_min=row.salary_min,
        salary_max=row.salary_max,
        salary_currency=row.salary_currency,
        salary_interval=cast(SalaryInterval | None, row.salary_interval),
        salary_raw=row.salary_raw,
        source_tags=tuple(row.source_tags or ()),
        labels=tuple(row.labels or ()),
        skills=tuple(row.skills or ()),
        description_clean=row.description_clean,
        seen_sources=tuple(dict(item) for item in (row.seen_sources or ())),
        raw_metadata_json=dict(row.raw_metadata_json or {}),
        status=cast(JobPostingStatus, row.status),
        is_expired=row.is_expired,
        expires_at=row.expires_at,
        posted_at=row.posted_at,
        first_seen_at=row.first_seen_at,
        last_seen_at=row.last_seen_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_sync_run_record(row: JobSyncRunModel) -> JobSyncRunRecord:
    return JobSyncRunRecord(
        id=row.id,
        owner_id=row.owner_id,
        trigger_type=cast(JobSyncTriggerType, row.trigger_type),
        status=cast(JobSyncStatus, row.status),
        boards_total=row.boards_total,
        boards_completed=row.boards_completed,
        fetched_count=row.fetched_count,
        inserted_count=row.inserted_count,
        updated_count=row.updated_count,
        deduped_count=row.deduped_count,
        pruned_count=row.pruned_count,
        board_results_json=dict(row.board_results_json or {}),
        started_at=row.started_at,
        finished_at=row.finished_at,
        error_summary=row.error_summary,
    )


class SqlJobRepository:
    """Async SQLAlchemy 2.x repository enforcing `owner_id` scoping across Job Scout tables."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list_watches(self, *, owner_id: UUID) -> list[JobWatchRecord]:
        async with self._session_factory() as session:
            rows = (
                await session.scalars(
                    select(JobWatchModel)
                    .where(JobWatchModel.owner_id == owner_id)
                    .order_by(desc(JobWatchModel.created_at), JobWatchModel.name)
                )
            ).all()
            return [_to_watch_record(row) for row in rows]

    async def get_watch(self, *, owner_id: UUID, watch_id: UUID) -> JobWatchRecord | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(JobWatchModel).where(
                    JobWatchModel.owner_id == owner_id,
                    JobWatchModel.id == watch_id,
                )
            )
            return _to_watch_record(row) if row is not None else None

    async def create_watch(self, *, owner_id: UUID, data: NewJobWatchData) -> JobWatchRecord:
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            async with session.begin():
                model = JobWatchModel(
                    id=uuid4(),
                    owner_id=owner_id,
                    name=data.name,
                    keywords=list(data.keywords),
                    location=data.location,
                    country=data.country,
                    include_remote=data.include_remote,
                    enabled_boards=list(data.enabled_boards),
                    ats_urls=list(data.ats_urls),
                    results_per_board=data.results_per_board,
                    max_age_days=data.max_age_days,
                    is_enabled=data.is_enabled,
                    last_scanned_at=None,
                    created_at=now,
                    updated_at=now,
                )
                session.add(model)
                await session.flush()
                return _to_watch_record(model)

    async def update_watch(
        self,
        *,
        owner_id: UUID,
        watch_id: UUID,
        data: UpdateJobWatchData,
    ) -> JobWatchRecord | None:
        now = datetime.now(UTC)
        values: dict[str, object] = {"updated_at": now}
        if data.name is not None:
            values["name"] = data.name
        if data.keywords is not None:
            values["keywords"] = list(data.keywords)
        if data.clear_location:
            values["location"] = None
        elif data.location is not None:
            values["location"] = data.location
        if data.country is not None:
            values["country"] = data.country
        if data.include_remote is not None:
            values["include_remote"] = data.include_remote
        if data.enabled_boards is not None:
            values["enabled_boards"] = list(data.enabled_boards)
        if data.ats_urls is not None:
            values["ats_urls"] = list(data.ats_urls)
        if data.results_per_board is not None:
            values["results_per_board"] = data.results_per_board
        if data.max_age_days is not None:
            values["max_age_days"] = data.max_age_days
        if data.is_enabled is not None:
            values["is_enabled"] = data.is_enabled

        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    update(JobWatchModel)
                    .where(
                        JobWatchModel.owner_id == owner_id,
                        JobWatchModel.id == watch_id,
                    )
                    .values(**values)
                    .returning(JobWatchModel)
                )
                row = (await session.execute(stmt)).scalar_one_or_none()
                return _to_watch_record(row) if row is not None else None

    async def delete_watch(self, *, owner_id: UUID, watch_id: UUID) -> bool:
        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    delete(JobWatchModel)
                    .where(
                        JobWatchModel.owner_id == owner_id,
                        JobWatchModel.id == watch_id,
                    )
                    .returning(JobWatchModel.id)
                )
                deleted_id = (await session.execute(stmt)).scalar_one_or_none()
                return deleted_id is not None

    async def mark_watch_scanned(
        self, *, owner_id: UUID, watch_id: UUID, scanned_at: datetime
    ) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    update(JobWatchModel)
                    .where(
                        JobWatchModel.owner_id == owner_id,
                        JobWatchModel.id == watch_id,
                    )
                    .values(last_scanned_at=scanned_at, updated_at=scanned_at)
                )

    @asynccontextmanager
    async def sync_execution_lock(
        self,
        *,
        owner_id: UUID,
        trigger_type: JobSyncTriggerType,
        boards_total: int,
        stale_after_seconds: float,
    ) -> AsyncIterator[JobSyncAcquisition]:
        """Acquire a per-owner PostgreSQL advisory lock + durable `running` row."""
        lock_key = _job_sync_advisory_lock_key(owner_id)
        lock_held = False
        acquisition: JobSyncAcquisition | None = None
        lock_session: AsyncSession | None = None

        async with AsyncExitStack() as stack:
            try:
                lock_session = await stack.enter_async_context(self._session_factory())
                now = datetime.now(UTC)
                stale_cutoff = now - timedelta(seconds=stale_after_seconds)

                async with lock_session.begin():
                    got_lock = bool(
                        (
                            await lock_session.execute(
                                text("SELECT pg_try_advisory_lock(:key)"),
                                {"key": lock_key},
                            )
                        ).scalar_one()
                    )
                    if got_lock:
                        lock_held = True
                        running_rows = (
                            await lock_session.scalars(
                                select(JobSyncRunModel)
                                .where(
                                    JobSyncRunModel.owner_id == owner_id,
                                    JobSyncRunModel.status == "running",
                                )
                                .order_by(desc(JobSyncRunModel.started_at))
                            )
                        ).all()
                        fresh_running = next(
                            (row for row in running_rows if row.started_at >= stale_cutoff),
                            None,
                        )
                        stale_ids = [
                            row.id for row in running_rows if row.started_at < stale_cutoff
                        ]
                        if stale_ids:
                            await lock_session.execute(
                                update(JobSyncRunModel)
                                .where(JobSyncRunModel.id.in_(stale_ids))
                                .values(
                                    status="failed",
                                    error_summary="Recovered stale running job scan.",
                                    finished_at=now,
                                )
                            )
                        if fresh_running is not None:
                            await lock_session.execute(
                                text("SELECT pg_advisory_unlock(:key)"),
                                {"key": lock_key},
                            )
                            lock_held = False
                            acquisition = JobSyncAcquisition(
                                run=_to_sync_run_record(fresh_running),
                                acquired=False,
                            )
                        else:
                            new_run = JobSyncRunModel(
                                id=uuid4(),
                                owner_id=owner_id,
                                trigger_type=trigger_type,
                                status="running",
                                boards_total=boards_total,
                                boards_completed=0,
                                fetched_count=0,
                                inserted_count=0,
                                updated_count=0,
                                deduped_count=0,
                                pruned_count=0,
                                board_results_json={},
                                started_at=now,
                                finished_at=None,
                                error_summary=None,
                            )
                            lock_session.add(new_run)
                            await lock_session.flush()
                            acquisition = JobSyncAcquisition(
                                run=_to_sync_run_record(new_run),
                                acquired=True,
                            )
            except IntegrityError:
                if lock_session is not None and lock_held:
                    await self._unlock_session_safely(lock_session, lock_key=lock_key)
                lock_held = False
                acquisition = None
            except DatabaseUnavailableError:
                if lock_session is not None and lock_held:
                    await self._unlock_session_safely(lock_session, lock_key=lock_key)
                raise
            except (ConnectionError, TimeoutError, OSError, SQLAlchemyError) as exc:
                if lock_session is not None and lock_held:
                    await self._unlock_session_safely(lock_session, lock_key=lock_key)
                log_event(
                    logger,
                    logging.ERROR,
                    "jobs_repository_db_error",
                    error_type=type(exc).__name__,
                )
                raise DatabaseUnavailableError(database_error_detail(exc)) from exc
            except BaseException:
                if lock_session is not None and lock_held:
                    await self._unlock_session_safely(lock_session, lock_key=lock_key)
                raise

            if not lock_held:
                await stack.aclose()
                if acquisition is None:
                    active_run = await self._wait_for_active_running_run(owner_id=owner_id)
                    if active_run is None:
                        active_run = await self.get_latest_sync_run(owner_id=owner_id)
                    if active_run is None:
                        raise DatabaseUnavailableError(
                            "Job scan lock is held, but no active sync run was found."
                        )
                    acquisition = JobSyncAcquisition(run=active_run, acquired=False)
                yield acquisition
                return

            assert acquisition is not None
            assert lock_session is not None
            try:
                yield acquisition
            finally:
                await self._unlock_session_safely(lock_session, lock_key=lock_key)

    async def _wait_for_active_running_run(self, *, owner_id: UUID) -> JobSyncRunRecord | None:
        for attempt in range(5):
            async with self._session_factory() as session:
                row = await session.scalar(
                    select(JobSyncRunModel)
                    .where(
                        JobSyncRunModel.owner_id == owner_id,
                        JobSyncRunModel.status == "running",
                    )
                    .order_by(desc(JobSyncRunModel.started_at))
                    .limit(1)
                )
                if row is not None:
                    return _to_sync_run_record(row)
            if attempt < 4:
                await asyncio.sleep(0.02)
        return None

    async def _unlock_session_safely(self, lock_session: AsyncSession, *, lock_key: int) -> None:
        cleanup_errors = (
            ConnectionError,
            TimeoutError,
            OSError,
            SQLAlchemyError,
            asyncio.CancelledError,
        )
        try:
            await lock_session.execute(
                text("SELECT pg_advisory_unlock(:key)"),
                {"key": lock_key},
            )
            await lock_session.commit()
        except cleanup_errors as exc:
            cancelled_exc = exc if isinstance(exc, asyncio.CancelledError) else None
            try:
                await lock_session.invalidate()
            except asyncio.CancelledError as inv_exc:
                if cancelled_exc is None:
                    cancelled_exc = inv_exc
            except (ConnectionError, TimeoutError, OSError, SQLAlchemyError):
                pass
            if cancelled_exc is exc:
                raise
            if cancelled_exc is not None:
                raise cancelled_exc from exc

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
    ) -> JobSyncRunRecord:
        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    update(JobSyncRunModel)
                    .where(JobSyncRunModel.id == run_id, JobSyncRunModel.owner_id == owner_id)
                    .values(
                        boards_total=boards_total,
                        boards_completed=boards_completed,
                        fetched_count=fetched_count,
                        inserted_count=inserted_count,
                        updated_count=updated_count,
                        deduped_count=deduped_count,
                        pruned_count=pruned_count,
                        board_results_json=dict(board_results_json),
                    )
                    .returning(JobSyncRunModel)
                )
                row = (await session.execute(stmt)).scalar_one()
                return _to_sync_run_record(row)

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
    ) -> JobSyncRunRecord:
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    update(JobSyncRunModel)
                    .where(JobSyncRunModel.id == run_id, JobSyncRunModel.owner_id == owner_id)
                    .values(
                        status=status,
                        boards_total=boards_total,
                        boards_completed=boards_completed,
                        fetched_count=fetched_count,
                        inserted_count=inserted_count,
                        updated_count=updated_count,
                        deduped_count=deduped_count,
                        pruned_count=pruned_count,
                        board_results_json=dict(board_results_json),
                        finished_at=now,
                        error_summary=error_summary[:500] if error_summary else None,
                    )
                    .returning(JobSyncRunModel)
                )
                row = (await session.execute(stmt)).scalar_one()
                return _to_sync_run_record(row)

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
    ) -> JobSyncRunRecord:
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    update(JobSyncRunModel)
                    .where(JobSyncRunModel.id == run_id, JobSyncRunModel.owner_id == owner_id)
                    .values(
                        status="failed",
                        boards_total=boards_total,
                        boards_completed=boards_completed,
                        fetched_count=fetched_count,
                        inserted_count=inserted_count,
                        updated_count=updated_count,
                        deduped_count=deduped_count,
                        pruned_count=pruned_count,
                        board_results_json=dict(board_results_json),
                        finished_at=now,
                        error_summary=error_summary[:500],
                    )
                    .returning(JobSyncRunModel)
                )
                row = (await session.execute(stmt)).scalar_one()
                return _to_sync_run_record(row)

    async def get_latest_sync_run(self, *, owner_id: UUID) -> JobSyncRunRecord | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(JobSyncRunModel)
                .where(JobSyncRunModel.owner_id == owner_id)
                .order_by(desc(JobSyncRunModel.started_at))
                .limit(1)
            )
            return _to_sync_run_record(row) if row is not None else None

    async def upsert_job_postings(
        self,
        *,
        owner_id: UUID,
        postings: Sequence[UpsertJobPostingData],
        dedup_window_days: int,
        max_age_days: int | None = None,
    ) -> PersistJobPostingsResult:
        if not postings:
            return PersistJobPostingsResult(0, 0, 0)

        now = datetime.now(UTC)
        dedup_cutoff = now - timedelta(days=max(1, dedup_window_days))
        inserted_count = 0
        updated_count = 0
        deduped_count = 0

        async with self._session_factory() as session:
            async with session.begin():
                for item in postings:
                    stage1 = await session.scalar(
                        select(JobPostingModel).where(
                            JobPostingModel.owner_id == owner_id,
                            JobPostingModel.canonical_url_hash == item.canonical_url_hash,
                        )
                    )
                    matched = stage1
                    is_stage2 = False
                    if matched is None:
                        matched = await session.scalar(
                            select(JobPostingModel)
                            .where(
                                JobPostingModel.owner_id == owner_id,
                                JobPostingModel.dedup_fingerprint == item.dedup_fingerprint,
                                JobPostingModel.last_seen_at >= dedup_cutoff,
                            )
                            .order_by(desc(JobPostingModel.last_seen_at))
                            .limit(1)
                        )
                        is_stage2 = matched is not None

                    if matched is not None:
                        use_incoming_ats = (
                            item.primary_board == "ats" and matched.primary_board != "ats"
                        )
                        next_board, next_url = _prefer_apply_url(
                            matched.primary_board,
                            matched.apply_url,
                            item.primary_board,
                            item.apply_url,
                        )
                        matched.primary_board = next_board
                        matched.apply_url = next_url
                        if (
                            use_incoming_ats
                            and matched.canonical_url_hash != item.canonical_url_hash
                        ):
                            collision_id = await session.scalar(
                                select(JobPostingModel.id).where(
                                    JobPostingModel.owner_id == owner_id,
                                    JobPostingModel.canonical_url_hash == item.canonical_url_hash,
                                    JobPostingModel.id != matched.id,
                                )
                            )
                            if collision_id is None:
                                matched.canonical_url_hash = item.canonical_url_hash
                        if use_incoming_ats and item.external_id is not None:
                            matched.external_id = item.external_id
                        if len(item.description_clean) > len(matched.description_clean):
                            matched.description_clean = item.description_clean
                        matched.source_tags = list(
                            merge_unique_strings(matched.source_tags, item.source_tags)
                        )
                        matched.labels = list(merge_unique_strings(matched.labels, item.labels))
                        matched.skills = list(merge_unique_strings(matched.skills, item.skills))
                        matched.seen_sources = list(
                            merge_seen_sources(matched.seen_sources, item.seen_sources)
                        )
                        if item.raw_metadata_json:
                            merged_meta = dict(matched.raw_metadata_json or {})
                            if use_incoming_ats:
                                merged_meta.update(item.raw_metadata_json)
                            else:
                                for mk, mv in item.raw_metadata_json.items():
                                    merged_meta.setdefault(mk, mv)
                            matched.raw_metadata_json = merged_meta
                        if matched.salary_min is None and item.salary_min is not None:
                            matched.salary_min = item.salary_min
                        if matched.salary_max is None and item.salary_max is not None:
                            matched.salary_max = item.salary_max
                        if matched.salary_currency is None and item.salary_currency is not None:
                            matched.salary_currency = item.salary_currency
                        if matched.salary_interval is None and item.salary_interval is not None:
                            matched.salary_interval = item.salary_interval
                        if matched.salary_raw is None and item.salary_raw is not None:
                            matched.salary_raw = item.salary_raw
                        if item.posted_at is not None and (
                            matched.posted_at is None or item.posted_at > matched.posted_at
                        ):
                            matched.posted_at = item.posted_at
                        if item.expires_at is not None and (
                            matched.expires_at is None or item.expires_at > matched.expires_at
                        ):
                            matched.expires_at = item.expires_at
                        if matched.city is None and item.city is not None:
                            matched.city = item.city
                        if matched.country is None and item.country is not None:
                            matched.country = item.country
                        if matched.work_mode == "unknown" and item.work_mode != "unknown":
                            matched.work_mode = item.work_mode
                        if matched.role_category == "other" and item.role_category != "other":
                            matched.role_category = item.role_category
                        if matched.seniority == "unknown" and item.seniority != "unknown":
                            matched.seniority = item.seniority
                        if (
                            matched.employment_type == "unknown"
                            and item.employment_type != "unknown"
                        ):
                            matched.employment_type = item.employment_type
                        matched.last_seen_at = max(matched.last_seen_at, item.fetched_at)
                        if matched.is_expired:
                            age_anchor = matched.posted_at or matched.first_seen_at
                            expired_by_deadline = (
                                matched.expires_at is not None and matched.expires_at < now
                            )
                            expired_by_age = (
                                matched.expires_at is None
                                and max_age_days is not None
                                and age_anchor < now - timedelta(days=max(1, max_age_days))
                            )
                            if not expired_by_deadline and not expired_by_age:
                                matched.is_expired = False
                        matched.updated_at = now
                        await session.flush()

                        if is_stage2:
                            deduped_count += 1
                        else:
                            updated_count += 1
                        continue

                    new_row = JobPostingModel(
                        id=uuid4(),
                        owner_id=owner_id,
                        primary_board=item.primary_board,
                        external_id=item.external_id,
                        apply_url=item.apply_url,
                        canonical_url_hash=item.canonical_url_hash,
                        dedup_fingerprint=item.dedup_fingerprint,
                        title=item.title,
                        company=item.company,
                        company_normalized=item.company_normalized,
                        location_raw=item.location_raw,
                        country=item.country,
                        city=item.city,
                        role_category=item.role_category,
                        work_mode=item.work_mode,
                        seniority=item.seniority,
                        employment_type=item.employment_type,
                        salary_min=item.salary_min,
                        salary_max=item.salary_max,
                        salary_currency=item.salary_currency,
                        salary_interval=item.salary_interval,
                        salary_raw=item.salary_raw,
                        source_tags=list(item.source_tags),
                        labels=list(item.labels),
                        skills=list(item.skills),
                        description_clean=item.description_clean,
                        seen_sources=[dict(s) for s in item.seen_sources],
                        raw_metadata_json=dict(item.raw_metadata_json),
                        status="new",
                        is_expired=False,
                        expires_at=item.expires_at,
                        posted_at=item.posted_at,
                        first_seen_at=item.fetched_at,
                        last_seen_at=item.fetched_at,
                        created_at=now,
                        updated_at=now,
                    )
                    session.add(new_row)
                    await session.flush()
                    inserted_count += 1

        return PersistJobPostingsResult(
            inserted_count=inserted_count,
            updated_count=updated_count,
            deduped_count=deduped_count,
        )

    async def list_job_postings(
        self,
        *,
        owner_id: UUID,
        filters: JobPostingFilters,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[JobPostingRecord], int]:
        bounded_limit = max(1, min(limit, 100))
        bounded_offset = max(0, offset)

        conditions: list[ColumnElement[bool]] = [JobPostingModel.owner_id == owner_id]
        if not filters.include_expired:
            conditions.append(JobPostingModel.is_expired.is_(False))
        if filters.status is not None:
            conditions.append(JobPostingModel.status == filters.status)
        if filters.role_category is not None:
            conditions.append(JobPostingModel.role_category == filters.role_category)
        if filters.work_mode is not None:
            conditions.append(JobPostingModel.work_mode == filters.work_mode)
        if filters.seniority is not None:
            conditions.append(JobPostingModel.seniority == filters.seniority)
        if filters.board is not None:
            conditions.append(
                or_(
                    JobPostingModel.primary_board == filters.board,
                    JobPostingModel.seen_sources.contains([{"board": filters.board}]),
                )
            )
        if filters.label is not None:
            conditions.append(JobPostingModel.labels.contains([filters.label]))
        if filters.skill is not None:
            conditions.append(JobPostingModel.skills.contains([filters.skill]))
        if filters.salary_disclosed:
            conditions.append(
                or_(
                    JobPostingModel.salary_min.is_not(None),
                    JobPostingModel.salary_max.is_not(None),
                )
            )
        if filters.query and filters.query.strip():
            pattern = f"%{_escape_like(filters.query.strip())}%"
            conditions.append(
                or_(
                    JobPostingModel.title.ilike(pattern, escape="\\"),
                    JobPostingModel.company.ilike(pattern, escape="\\"),
                    JobPostingModel.description_clean.ilike(pattern, escape="\\"),
                    JobPostingModel.location_raw.ilike(pattern, escape="\\"),
                )
            )

        async with self._session_factory() as session:
            total = int(
                (
                    await session.scalar(
                        select(func.count()).select_from(JobPostingModel).where(*conditions)
                    )
                )
                or 0
            )
            stmt = select(JobPostingModel).where(*conditions)
            if filters.sort == "salary_desc":
                salary_order = func.coalesce(
                    JobPostingModel.salary_max, JobPostingModel.salary_min, -1
                )
                stmt = stmt.order_by(
                    desc(salary_order),
                    desc(func.coalesce(JobPostingModel.posted_at, JobPostingModel.last_seen_at)),
                    desc(JobPostingModel.id),
                )
            else:
                stmt = stmt.order_by(
                    desc(func.coalesce(JobPostingModel.posted_at, JobPostingModel.last_seen_at)),
                    desc(JobPostingModel.last_seen_at),
                    desc(JobPostingModel.id),
                )

            rows = (await session.scalars(stmt.limit(bounded_limit).offset(bounded_offset))).all()
            return [_to_posting_record(row) for row in rows], total

    async def get_job_posting_facets(
        self,
        *,
        owner_id: UUID,
        status: JobPostingStatus | None = None,
        include_expired: bool = False,
    ) -> JobPostingFacets:
        conditions: list[ColumnElement[bool]] = [JobPostingModel.owner_id == owner_id]
        if not include_expired:
            conditions.append(JobPostingModel.is_expired.is_(False))
        if status is not None:
            conditions.append(JobPostingModel.status == status)

        def _group_scalar_stmt(column: InstrumentedAttribute[str]) -> Select[str, int]:
            cnt = func.count()
            return (
                select(column, cnt).where(*conditions).group_by(column).order_by(desc(cnt), column)
            )

        def _group_array_stmt(column: InstrumentedAttribute[list[str]]) -> Select[str, int]:
            sub = select(func.unnest(column).label("val")).where(*conditions).subquery()
            cnt = func.count()
            return (
                select(sub.c.val, cnt).group_by(sub.c.val).order_by(desc(cnt), sub.c.val).limit(25)
            )

        def _to_facet_counts(rows: Sequence[Row[str, int]]) -> tuple[JobFacetCount, ...]:
            items: list[JobFacetCount] = []
            for row in rows:
                val, count = row._tuple()
                if val and val.strip():
                    items.append(JobFacetCount(value=val, count=int(count)))
            return tuple(items)

        async with self._session_factory() as session:
            role_rows = (
                await session.execute(_group_scalar_stmt(JobPostingModel.role_category))
            ).all()
            work_mode_rows = (
                await session.execute(_group_scalar_stmt(JobPostingModel.work_mode))
            ).all()
            seniority_rows = (
                await session.execute(_group_scalar_stmt(JobPostingModel.seniority))
            ).all()
            board_rows = (
                await session.execute(_group_scalar_stmt(JobPostingModel.primary_board))
            ).all()
            label_rows = (await session.execute(_group_array_stmt(JobPostingModel.labels))).all()
            skill_rows = (await session.execute(_group_array_stmt(JobPostingModel.skills))).all()

        return JobPostingFacets(
            role_categories=_to_facet_counts(role_rows),
            work_modes=_to_facet_counts(work_mode_rows),
            seniorities=_to_facet_counts(seniority_rows),
            boards=_to_facet_counts(board_rows),
            top_labels=_to_facet_counts(label_rows),
            top_skills=_to_facet_counts(skill_rows),
        )

    async def get_job_posting(self, *, owner_id: UUID, posting_id: UUID) -> JobPostingRecord | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(JobPostingModel).where(
                    JobPostingModel.owner_id == owner_id,
                    JobPostingModel.id == posting_id,
                )
            )
            return _to_posting_record(row) if row is not None else None

    async def update_job_posting_status(
        self,
        *,
        owner_id: UUID,
        posting_id: UUID,
        status: JobPostingStatus,
    ) -> JobPostingRecord | None:
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    update(JobPostingModel)
                    .where(
                        JobPostingModel.owner_id == owner_id,
                        JobPostingModel.id == posting_id,
                    )
                    .values(
                        status=status,
                        updated_at=now,
                    )
                    .returning(JobPostingModel)
                )
                row = (await session.execute(stmt)).scalar_one_or_none()
                return _to_posting_record(row) if row is not None else None

    async def prune_expired_postings(
        self,
        *,
        owner_id: UUID,
        now: datetime,
        max_age_days: int,
        completed_ats_urls: Sequence[str],
        seen_ats_url_hashes: Mapping[str, frozenset[str] | set[str]],
    ) -> PruneExpiredPostingsResult:
        age_cutoff = now - timedelta(days=max(1, max_age_days))
        normalized_completed = [
            normalize_ats_board_url(url) for url in completed_ats_urls if url and url.strip()
        ]
        normalized_seen: dict[str, set[str]] = {
            normalize_ats_board_url(board_url): set(hashes)
            for board_url, hashes in seen_ats_url_hashes.items()
            if board_url and board_url.strip()
        }

        async with self._session_factory() as session:
            async with session.begin():
                missing_ats_ids: list[UUID] = []
                if normalized_completed:
                    candidate_rows = (
                        await session.execute(
                            select(
                                JobPostingModel.id,
                                JobPostingModel.canonical_url_hash,
                                JobPostingModel.apply_url,
                                JobPostingModel.raw_metadata_json,
                                JobPostingModel.seen_sources,
                            ).where(
                                JobPostingModel.owner_id == owner_id,
                                or_(
                                    JobPostingModel.status.in_(("new", "ignored")),
                                    JobPostingModel.is_expired.is_(False),
                                ),
                            )
                        )
                    ).all()
                    for row in candidate_rows:
                        row_id, url_hash, apply_url, raw_meta, seen_srcs = cast(
                            tuple[
                                UUID,
                                str,
                                str,
                                Mapping[str, object] | None,
                                Sequence[Mapping[str, object]] | None,
                            ],
                            tuple(row),
                        )
                        if is_missing_from_completed_ats(
                            canonical_url_hash=url_hash,
                            apply_url=apply_url,
                            raw_metadata_json=raw_meta or {},
                            seen_sources=seen_srcs or (),
                            completed_ats_urls=normalized_completed,
                            seen_ats_url_hashes=normalized_seen,
                        ):
                            missing_ats_ids.append(row_id)

                expired_clauses: list[ColumnElement[bool]] = [
                    JobPostingModel.expires_at.is_not(None) & (JobPostingModel.expires_at < now),
                    JobPostingModel.expires_at.is_(None)
                    & (
                        func.coalesce(JobPostingModel.posted_at, JobPostingModel.first_seen_at)
                        < age_cutoff
                    ),
                ]
                if missing_ats_ids:
                    expired_clauses.append(JobPostingModel.id.in_(missing_ats_ids))
                expired_expr = or_(*expired_clauses)

                deleted_ids = (
                    (
                        await session.execute(
                            delete(JobPostingModel)
                            .where(
                                JobPostingModel.owner_id == owner_id,
                                JobPostingModel.status.in_(("new", "ignored")),
                                expired_expr,
                            )
                            .returning(JobPostingModel.id)
                        )
                    )
                    .scalars()
                    .all()
                )

                marked_ids = (
                    (
                        await session.execute(
                            update(JobPostingModel)
                            .where(
                                JobPostingModel.owner_id == owner_id,
                                JobPostingModel.status.in_(("saved", "applied")),
                                JobPostingModel.is_expired.is_(False),
                                expired_expr,
                            )
                            .values(is_expired=True, updated_at=now)
                            .returning(JobPostingModel.id)
                        )
                    )
                    .scalars()
                    .all()
                )

                return PruneExpiredPostingsResult(
                    deleted_count=len(deleted_ids),
                    marked_expired_count=len(marked_ids),
                )

    async def delete_job_posting(self, *, owner_id: UUID, posting_id: UUID) -> bool:
        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    delete(JobPostingModel)
                    .where(
                        JobPostingModel.owner_id == owner_id,
                        JobPostingModel.id == posting_id,
                    )
                    .returning(JobPostingModel.id)
                )
                deleted_id = (await session.execute(stmt)).scalar_one_or_none()
                return deleted_id is not None
