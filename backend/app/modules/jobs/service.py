"""Application service owning Job Watch configuration, scan locking, and Job Posting reads."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

import httpx

from app.core.actor import ActorContext
from app.core.errors import AppError
from app.core.logging import log_event
from app.infrastructure.http_safety import UnsafeOutboundUrlError, validate_outbound_url
from app.modules.jobs.adapters.common import JobBoardHttpError
from app.modules.jobs.domain import (
    ONBOARDING_ROLE_PRESETS,
    STARTER_ATS_PRESETS,
    SUPPORTED_BOARDS,
    BoardDefinition,
    JobPostingStatus,
    JobSyncTriggerType,
    OnboardingRolePreset,
    RoleCategory,
    StarterAtsPreset,
    WorkMode,
    canonicalize_job_url,
    compute_canonical_url_hash,
    compute_dedup_fingerprint,
    normalize_company_name,
)
from app.modules.jobs.errors import (
    InvalidJobWatchConfigError,
    JobPostingNotFoundError,
    JobWatchNotFoundError,
    UnsafeJobWatchUrlError,
)
from app.modules.jobs.labeling import classify_job_fields
from app.modules.jobs.ports import (
    BoardFetchResult,
    JobEnricher,
    JobPostingFacets,
    JobPostingFilters,
    JobPostingRecord,
    JobSourceAdapter,
    JobsRepository,
    JobSyncExecutionResult,
    JobSyncRunRecord,
    JobWatchRecord,
    NewJobWatchData,
    NoOpJobEnricher,
    RawJobCandidate,
    UpdateJobWatchData,
    UpsertJobPostingData,
)

logger = logging.getLogger("omnibrief.jobs.service")
UrlValidator = Callable[[str], Awaitable[str]]
_SUPPORTED_BOARD_IDS = frozenset(board.id for board in SUPPORTED_BOARDS)


@dataclass(frozen=True)
class JobsSyncConfig:
    """Scoped Job Scout execution limits injected into `JobsService` (`CONF-01`)."""

    max_age_days: int = 21
    dedup_window_days: int = 30
    fetch_timeout_seconds: float = 25.0
    sync_timeout_seconds: float = 600.0
    results_per_board: int = 25


@dataclass(frozen=True)
class JobsBoardsMetadata:
    """Supported boards, onboarding role presets, and starter ATS presets."""

    boards: tuple[BoardDefinition, ...]
    role_presets: tuple[OnboardingRolePreset, ...]
    ats_presets: tuple[StarterAtsPreset, ...]


async def _default_url_validator(url: str) -> str:
    return await validate_outbound_url(url)


def _safe_canonicalize_url(raw_url: str) -> str:
    """Canonicalize an ATS/job URL, falling back to a stripped form if malformed."""
    trimmed = raw_url.strip()
    try:
        return canonicalize_job_url(trimmed)
    except ValueError:
        return trimmed.rstrip("/")


def _sanitize_sync_exception(exc: Exception) -> str:
    """Map caught exceptions to safe user-facing summaries without leaking internals (`API-08`)."""
    if isinstance(exc, AppError):
        return exc.detail
    if isinstance(exc, (UnsafeOutboundUrlError, JobBoardHttpError)):
        return str(exc)
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "Timed out waiting for board response"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"Upstream board returned HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.HTTPError):
        return f"Connection error during board scan ({type(exc).__name__})"
    return f"{type(exc).__name__} during board scan"


def _merge_board_result(
    existing: object,
    *,
    status: Literal["completed", "partial", "failed"],
    fetched: int,
    inserted: int,
    updated: int,
    deduped: int,
    error: str | None,
    completed_ats_urls: Sequence[str] = (),
) -> dict[str, object]:
    """Aggregate per-board scan metrics across multiple watches without overwriting."""
    prev = existing if isinstance(existing, Mapping) else None
    if prev is None:
        errors = [error] if error else []
        entry: dict[str, object] = {
            "status": status,
            "fetched": fetched,
            "inserted": inserted,
            "updated": updated,
            "deduped": deduped,
            "watches_count": 1,
            "error": error,
        }
        if errors:
            entry["errors"] = errors
        if completed_ats_urls:
            entry["completed_ats_urls"] = list(dict.fromkeys(completed_ats_urls))
        return entry

    prev_status = str(prev.get("status") or "completed")
    next_status = status if prev_status == status else "partial"
    prev_errors_raw = prev.get("errors")
    merged_errors: list[str] = (
        [str(e) for e in prev_errors_raw if isinstance(e, str) and e]
        if isinstance(prev_errors_raw, Sequence) and not isinstance(prev_errors_raw, str)
        else []
    )
    prev_error_str = prev.get("error")
    if isinstance(prev_error_str, str) and prev_error_str and prev_error_str not in merged_errors:
        merged_errors.insert(0, prev_error_str)
    if error and error not in merged_errors:
        merged_errors.append(error)

    prev_ats_raw = prev.get("completed_ats_urls")
    prev_ats = (
        [str(u) for u in prev_ats_raw if isinstance(u, str) and u]
        if isinstance(prev_ats_raw, Sequence) and not isinstance(prev_ats_raw, str)
        else []
    )
    merged_ats = list(dict.fromkeys((*prev_ats, *completed_ats_urls)))

    prev_fetched = int(prev.get("fetched") or 0) if isinstance(prev.get("fetched"), int) else 0
    prev_inserted = int(prev.get("inserted") or 0) if isinstance(prev.get("inserted"), int) else 0
    prev_updated = int(prev.get("updated") or 0) if isinstance(prev.get("updated"), int) else 0
    prev_deduped = int(prev.get("deduped") or 0) if isinstance(prev.get("deduped"), int) else 0
    prev_watches = (
        int(prev.get("watches_count") or 1) if isinstance(prev.get("watches_count"), int) else 1
    )

    merged: dict[str, object] = {
        "status": next_status,
        "fetched": prev_fetched + fetched,
        "inserted": prev_inserted + inserted,
        "updated": prev_updated + updated,
        "deduped": prev_deduped + deduped,
        "watches_count": prev_watches + 1,
        "error": "; ".join(merged_errors) if merged_errors else None,
    }
    if merged_errors:
        merged["errors"] = merged_errors
    if merged_ats:
        merged["completed_ats_urls"] = merged_ats
    return merged


def _validate_enabled_boards(enabled_boards: Sequence[str]) -> tuple[str, ...]:
    """Normalize and validate requested board IDs against `SUPPORTED_BOARDS`."""
    cleaned = tuple(dict.fromkeys(b.strip().lower() for b in enabled_boards if b and b.strip()))
    unknown = [board_id for board_id in cleaned if board_id not in _SUPPORTED_BOARD_IDS]
    if unknown:
        raise InvalidJobWatchConfigError(f"Unsupported Job Board ID(s): {', '.join(unknown)}")
    return cleaned


class JobsService:
    """Application service enforcing `ActorContext` ownership across Job Scout operations."""

    def __init__(
        self,
        *,
        repository: JobsRepository,
        adapters: Mapping[str, JobSourceAdapter],
        sync_config: JobsSyncConfig | None = None,
        enricher: JobEnricher | None = None,
        url_validator: UrlValidator | None = None,
    ) -> None:
        self._repository = repository
        self._adapters = dict(adapters)
        self._sync_config = sync_config if sync_config is not None else JobsSyncConfig()
        self._enricher: JobEnricher = enricher if enricher is not None else NoOpJobEnricher()
        self._url_validator: UrlValidator = (
            url_validator if url_validator is not None else _default_url_validator
        )
        self._background_sync_tasks: set[asyncio.Task[None]] = set()

    async def get_boards_metadata(self, *, actor: ActorContext) -> JobsBoardsMetadata:
        """Return supported Job Boards, role presets, and curated starter ATS presets."""
        _ = actor.user_id
        boards = tuple(
            BoardDefinition(
                id=board.id,
                name=board.name,
                track=board.track,
                region=board.region,
                is_available=(board.id in self._adapters) or board.is_available,
                enabled_by_default=board.enabled_by_default,
                description=board.description,
            )
            for board in SUPPORTED_BOARDS
        )
        return JobsBoardsMetadata(
            boards=boards,
            role_presets=ONBOARDING_ROLE_PRESETS,
            ats_presets=STARTER_ATS_PRESETS,
        )

    async def list_watches(self, *, actor: ActorContext) -> list[JobWatchRecord]:
        """Return all Job Watches owned by `actor.user_id`."""
        return await self._repository.list_watches(owner_id=actor.user_id)

    async def _validate_ats_urls(self, ats_urls: Sequence[str]) -> tuple[str, ...]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw_url in ats_urls:
            trimmed = raw_url.strip()
            if not trimmed:
                continue
            try:
                validated = await self._url_validator(trimmed)
                canonical = canonicalize_job_url(validated)
            except (UnsafeOutboundUrlError, ValueError) as exc:
                raise UnsafeJobWatchUrlError(
                    f"ATS board URL rejected by outbound safety policy: {exc}"
                ) from exc
            if canonical not in seen:
                seen.add(canonical)
                cleaned.append(canonical)
        return tuple(cleaned)

    async def create_watch(
        self,
        *,
        actor: ActorContext,
        name: str,
        keywords: Sequence[str],
        location: str | None = None,
        country: str = "Vietnam",
        include_remote: bool = True,
        enabled_boards: Sequence[str] | None = None,
        ats_urls: Sequence[str] = (),
        results_per_board: int | None = None,
        max_age_days: int | None = None,
        is_enabled: bool = True,
    ) -> JobWatchRecord:
        """Validate and create a Job Watch scoped to `actor.user_id`."""
        cleaned_name = name.strip()
        if not cleaned_name:
            raise InvalidJobWatchConfigError("Job Watch name cannot be empty.")

        cleaned_keywords = tuple(kw.strip() for kw in keywords if kw and kw.strip())
        validated_ats_urls = await self._validate_ats_urls(ats_urls)
        if not cleaned_keywords and not validated_ats_urls:
            raise InvalidJobWatchConfigError(
                "Provide at least one search keyword or ATS board URL."
            )

        if enabled_boards is None:
            if not cleaned_keywords and validated_ats_urls:
                cleaned_boards: tuple[str, ...] = ("ats",)
            else:
                default_boards = [b.id for b in SUPPORTED_BOARDS if b.enabled_by_default]
                if validated_ats_urls and "ats" not in default_boards:
                    default_boards.append("ats")
                cleaned_boards = tuple(default_boards)
        else:
            cleaned_boards = _validate_enabled_boards(enabled_boards) or tuple(
                b.id for b in SUPPORTED_BOARDS if b.enabled_by_default
            )

        data = NewJobWatchData(
            name=cleaned_name,
            keywords=cleaned_keywords,
            location=location.strip() if location and location.strip() else None,
            country=country.strip() or "Vietnam",
            include_remote=include_remote,
            enabled_boards=cleaned_boards,
            ats_urls=validated_ats_urls,
            results_per_board=(
                results_per_board
                if results_per_board is not None
                else self._sync_config.results_per_board
            ),
            max_age_days=(
                max_age_days if max_age_days is not None else self._sync_config.max_age_days
            ),
            is_enabled=is_enabled,
        )
        return await self._repository.create_watch(owner_id=actor.user_id, data=data)

    async def update_watch(
        self,
        *,
        actor: ActorContext,
        watch_id: UUID,
        name: str | None = None,
        keywords: Sequence[str] | None = None,
        location: str | None = None,
        clear_location: bool = False,
        country: str | None = None,
        include_remote: bool | None = None,
        enabled_boards: Sequence[str] | None = None,
        ats_urls: Sequence[str] | None = None,
        results_per_board: int | None = None,
        max_age_days: int | None = None,
        is_enabled: bool | None = None,
    ) -> JobWatchRecord:
        """Validate partial updates, enforce SSRF policy, and persist Job Watch changes."""
        existing = await self._repository.get_watch(owner_id=actor.user_id, watch_id=watch_id)
        if existing is None:
            raise JobWatchNotFoundError("Requested Job Watch was not found.")

        cleaned_name: str | None = None
        if name is not None:
            cleaned_name = name.strip()
            if not cleaned_name:
                raise InvalidJobWatchConfigError("Job Watch name cannot be empty.")

        cleaned_keywords: tuple[str, ...] | None = None
        if keywords is not None:
            cleaned_keywords = tuple(kw.strip() for kw in keywords if kw and kw.strip())

        validated_ats_urls: tuple[str, ...] | None = None
        if ats_urls is not None:
            validated_ats_urls = await self._validate_ats_urls(ats_urls)

        effective_keywords = cleaned_keywords if cleaned_keywords is not None else existing.keywords
        effective_ats_urls = (
            validated_ats_urls if validated_ats_urls is not None else existing.ats_urls
        )
        if not effective_keywords and not effective_ats_urls:
            raise InvalidJobWatchConfigError(
                "Provide at least one search keyword or ATS board URL."
            )

        cleaned_boards: tuple[str, ...] | None = None
        if enabled_boards is not None:
            cleaned_boards = _validate_enabled_boards(enabled_boards)
            if not cleaned_boards:
                raise InvalidJobWatchConfigError("Select at least one Job Board.")

        cleaned_country: str | None = None
        if country is not None:
            cleaned_country = country.strip() or "Vietnam"

        resolved_location: str | None = None
        resolved_clear_location = clear_location
        if location is not None:
            trimmed_location = location.strip()
            if trimmed_location:
                resolved_location = trimmed_location
                resolved_clear_location = False
            else:
                resolved_clear_location = True

        data = UpdateJobWatchData(
            name=cleaned_name,
            keywords=cleaned_keywords,
            location=resolved_location,
            clear_location=resolved_clear_location,
            country=cleaned_country,
            include_remote=include_remote,
            enabled_boards=cleaned_boards,
            ats_urls=validated_ats_urls,
            results_per_board=results_per_board,
            max_age_days=max_age_days,
            is_enabled=is_enabled,
        )
        updated = await self._repository.update_watch(
            owner_id=actor.user_id,
            watch_id=watch_id,
            data=data,
        )
        if updated is None:
            raise JobWatchNotFoundError("Requested Job Watch was not found.")
        return updated

    async def delete_watch(self, *, actor: ActorContext, watch_id: UUID) -> None:
        """Delete a Job Watch owned by `actor.user_id` or raise 404."""
        deleted = await self._repository.delete_watch(owner_id=actor.user_id, watch_id=watch_id)
        if not deleted:
            raise JobWatchNotFoundError("Requested Job Watch was not found.")

    async def onboard_watches(
        self,
        *,
        actor: ActorContext,
        roles: Sequence[RoleCategory],
        work_modes: Sequence[WorkMode] = ("remote", "hybrid"),
        cities: Sequence[str] = (),
        include_starter_ats: bool = False,
        background: bool = False,
    ) -> tuple[list[JobWatchRecord], JobSyncExecutionResult]:
        """Create starter Job Watch from 1-3 roles and trigger the initial scan."""
        unique_roles = list(dict.fromkeys(roles))
        if not unique_roles or len(unique_roles) > 3:
            raise InvalidJobWatchConfigError(
                "Select between 1 and 3 target roles for Job Scout onboarding."
            )

        preset_by_id = {preset.id: preset for preset in ONBOARDING_ROLE_PRESETS}
        keywords: list[str] = []
        role_labels: list[str] = []
        for role_id in unique_roles:
            preset = preset_by_id.get(role_id)
            if preset is None:
                raise InvalidJobWatchConfigError(f"Unsupported onboarding role preset: {role_id}")
            role_labels.append(preset.label)
            keywords.append(preset.keywords[0])

        cleaned_cities: list[str] = []
        seen_city_keys: set[str] = set()
        for raw_city in cities:
            trimmed = raw_city.strip()
            if not trimmed:
                continue
            key = trimmed.casefold()
            if key not in seen_city_keys:
                seen_city_keys.add(key)
                cleaned_cities.append(trimmed)

        explicit_remote = ("remote" in work_modes) if work_modes else (not cleaned_cities)
        default_boards = [board.id for board in SUPPORTED_BOARDS if board.enabled_by_default]
        starter_ats_urls = (
            [preset.ats_url for preset in STARTER_ATS_PRESETS] if include_starter_ats else []
        )
        base_name = " · ".join(role_labels[:3])

        watches: list[JobWatchRecord] = []
        if not cleaned_cities:
            boards = list(default_boards)
            if starter_ats_urls and "ats" in self._adapters and "ats" not in boards:
                boards.append("ats")
            watches.append(
                await self.create_watch(
                    actor=actor,
                    name=base_name,
                    keywords=keywords,
                    location="Remote" if explicit_remote else None,
                    country="Vietnam",
                    include_remote=explicit_remote,
                    enabled_boards=boards,
                    ats_urls=starter_ats_urls,
                )
            )
        else:
            for idx, city in enumerate(cleaned_cities):
                is_global_remote = city.lower() == "global remote"
                watch_location = "Remote" if is_global_remote else city
                watch_remote = True if is_global_remote else explicit_remote
                watch_name = (
                    base_name if len(cleaned_cities) == 1 else f"{base_name} · {city}"[:120]
                )
                watch_ats_urls = starter_ats_urls if idx == 0 else []
                boards = list(default_boards)
                if watch_ats_urls and "ats" in self._adapters and "ats" not in boards:
                    boards.append("ats")
                watches.append(
                    await self.create_watch(
                        actor=actor,
                        name=watch_name,
                        keywords=keywords,
                        location=watch_location,
                        country="Vietnam",
                        include_remote=watch_remote,
                        enabled_boards=boards,
                        ats_urls=watch_ats_urls,
                    )
                )

        sync_result = await self.trigger_sync(
            actor=actor,
            watch_ids=[w.id for w in watches],
            trigger_type="onboarding",
            background=background,
        )
        return watches, sync_result

    async def get_latest_sync_run(self, *, actor: ActorContext) -> JobSyncRunRecord | None:
        """Return the Owner's most recent Job Scout scan run."""
        return await self._repository.get_latest_sync_run(owner_id=actor.user_id)

    def _resolve_watch_boards(self, watch: JobWatchRecord) -> list[str]:
        return [board for board in watch.enabled_boards if board in self._adapters]

    async def trigger_sync(
        self,
        *,
        actor: ActorContext,
        watch_id: UUID | None = None,
        watch_ids: Sequence[UUID] | None = None,
        trigger_type: JobSyncTriggerType = "manual",
        background: bool = False,
    ) -> JobSyncExecutionResult:
        """Trigger or attach to an active per-Owner Job Scout scan."""
        target_watches: list[JobWatchRecord]
        all_watches = await self._repository.list_watches(owner_id=actor.user_id)
        is_scoped_sync = watch_id is not None or watch_ids is not None
        if watch_ids is not None:
            target_watches = []
            for wid in dict.fromkeys(watch_ids):
                watch = await self._repository.get_watch(owner_id=actor.user_id, watch_id=wid)
                if watch is None:
                    raise JobWatchNotFoundError("Requested Job Watch was not found.")
                target_watches.append(watch)
        elif watch_id is not None:
            watch = await self._repository.get_watch(owner_id=actor.user_id, watch_id=watch_id)
            if watch is None:
                raise JobWatchNotFoundError("Requested Job Watch was not found.")
            target_watches = [watch]
        else:
            target_watches = [w for w in all_watches if w.is_enabled]

        enabled_max_age_days = max(
            (w.max_age_days for w in all_watches if w.is_enabled),
            default=self._sync_config.max_age_days,
        )
        if is_scoped_sync:
            effective_max_age_days = max(
                self._sync_config.max_age_days,
                enabled_max_age_days,
                *(w.max_age_days for w in target_watches),
            )
        else:
            effective_max_age_days = (
                max(w.max_age_days for w in target_watches)
                if target_watches
                else self._sync_config.max_age_days
            )

        boards_total = sum(len(self._resolve_watch_boards(w)) for w in target_watches)

        if background:
            return await self._start_background_sync(
                actor=actor,
                watches=target_watches,
                boards_total=boards_total,
                trigger_type=trigger_type,
                effective_max_age_days=effective_max_age_days,
            )

        async with self._repository.sync_execution_lock(
            owner_id=actor.user_id,
            trigger_type=trigger_type,
            boards_total=boards_total,
            stale_after_seconds=self._sync_config.sync_timeout_seconds,
        ) as acquisition:
            if not acquisition.acquired:
                log_event(
                    logger,
                    logging.INFO,
                    "jobs_sync_skipped_already_running",
                    owner_id=str(actor.user_id),
                    trigger_type=trigger_type,
                    active_run_id=str(acquisition.run.id),
                )
                return JobSyncExecutionResult(run=acquisition.run, already_running=True)

            completed_run = await self._execute_acquired_sync(
                actor=actor,
                watches=target_watches,
                run=acquisition.run,
                boards_total=boards_total,
                effective_max_age_days=effective_max_age_days,
            )
            return JobSyncExecutionResult(run=completed_run, already_running=False)

    async def _start_background_sync(
        self,
        *,
        actor: ActorContext,
        watches: Sequence[JobWatchRecord],
        boards_total: int,
        trigger_type: JobSyncTriggerType,
        effective_max_age_days: int | None = None,
    ) -> JobSyncExecutionResult:
        loop = asyncio.get_running_loop()
        ready_future: asyncio.Future[JobSyncExecutionResult] = loop.create_future()

        async def _runner() -> None:
            try:
                async with self._repository.sync_execution_lock(
                    owner_id=actor.user_id,
                    trigger_type=trigger_type,
                    boards_total=boards_total,
                    stale_after_seconds=self._sync_config.sync_timeout_seconds,
                ) as acquisition:
                    initial = JobSyncExecutionResult(
                        run=acquisition.run,
                        already_running=not acquisition.acquired,
                    )
                    if not ready_future.done():
                        ready_future.set_result(initial)
                    if not acquisition.acquired:
                        return
                    await self._execute_acquired_sync(
                        actor=actor,
                        watches=watches,
                        run=acquisition.run,
                        boards_total=boards_total,
                        effective_max_age_days=effective_max_age_days,
                    )
            except BaseException as exc:
                if not ready_future.done():
                    ready_future.set_exception(exc)

        task = asyncio.create_task(_runner())
        self._background_sync_tasks.add(task)
        task.add_done_callback(self._background_sync_tasks.discard)
        return await ready_future

    async def _build_upsert_posting(
        self,
        candidate: RawJobCandidate,
        *,
        fetched_at: datetime,
    ) -> UpsertJobPostingData | None:
        try:
            canonical_url = canonicalize_job_url(candidate.apply_url)
        except ValueError:
            return None

        classified = classify_job_fields(
            title=candidate.title,
            company=candidate.company,
            location_raw=candidate.location_raw,
            country=candidate.country,
            description_raw=candidate.description_raw,
            source_tags=candidate.source_tags,
            native_role_category=candidate.native_role_category,
            native_work_mode=candidate.native_work_mode,
            native_seniority=candidate.native_seniority,
            native_employment_type=candidate.native_employment_type,
            is_remote=candidate.is_remote,
            salary_raw=candidate.salary_raw,
            salary_min_amount=candidate.salary_min_amount,
            salary_max_amount=candidate.salary_max_amount,
            salary_currency=candidate.salary_currency,
            salary_interval=candidate.salary_interval,
        )
        city = candidate.city or classified.city
        country = candidate.country or classified.country
        company_norm = normalize_company_name(candidate.company)
        url_hash = compute_canonical_url_hash(canonical_url)
        dedup_fp = compute_dedup_fingerprint(
            company=candidate.company,
            title=candidate.title,
            city=city,
            work_mode=classified.work_mode,
        )
        seen_entry: dict[str, object] = {
            "board": candidate.board,
            "external_id": candidate.external_id,
            "apply_url": canonical_url,
            "seen_at": fetched_at.isoformat(),
        }
        raw_meta = dict(candidate.raw_metadata)
        if candidate.ats_board_url:
            norm_ats_board = _safe_canonicalize_url(candidate.ats_board_url)
            seen_entry["ats_board_url"] = norm_ats_board
            raw_meta.setdefault("ats_board_url", norm_ats_board)

        item = UpsertJobPostingData(
            primary_board=candidate.board,
            external_id=candidate.external_id,
            apply_url=canonical_url,
            canonical_url_hash=url_hash,
            dedup_fingerprint=dedup_fp,
            title=candidate.title.strip(),
            company=candidate.company.strip(),
            company_normalized=company_norm,
            location_raw=candidate.location_raw,
            country=country,
            city=city,
            role_category=classified.role_category,
            work_mode=classified.work_mode,
            seniority=classified.seniority,
            employment_type=classified.employment_type,
            salary_min=classified.salary.salary_min,
            salary_max=classified.salary.salary_max,
            salary_currency=classified.salary.salary_currency,
            salary_interval=classified.salary.salary_interval,
            salary_raw=classified.salary.salary_raw,
            source_tags=classified.source_tags,
            labels=classified.labels,
            skills=classified.skills,
            description_clean=classified.description_clean,
            seen_sources=(seen_entry,),
            raw_metadata_json=raw_meta,
            expires_at=candidate.expires_at,
            posted_at=candidate.posted_at,
            fetched_at=fetched_at,
        )
        return await self._enricher.enrich(item)

    async def _execute_acquired_sync(
        self,
        *,
        actor: ActorContext,
        watches: Sequence[JobWatchRecord],
        run: JobSyncRunRecord,
        boards_total: int,
        effective_max_age_days: int | None = None,
    ) -> JobSyncRunRecord:
        boards_completed = 0
        fetched_count = 0
        inserted_count = 0
        updated_count = 0
        deduped_count = 0
        pruned_count = 0
        board_results: dict[str, object] = {}
        board_errors: list[str] = []
        completed_ats_urls: set[str] = set()
        seen_ats_url_hashes: dict[str, set[str]] = {}
        resolved_max_age_days = (
            effective_max_age_days
            if effective_max_age_days is not None
            else (
                max(w.max_age_days for w in watches) if watches else self._sync_config.max_age_days
            )
        )

        try:
            for watch in watches:
                watch_boards = self._resolve_watch_boards(watch)
                results_limit = min(watch.results_per_board, self._sync_config.results_per_board)
                for board_name in watch_boards:
                    adapter = self._adapters[board_name]
                    now = datetime.now(UTC)
                    try:
                        fetch_res = await adapter.fetch(watch=watch, results_limit=results_limit)
                    except Exception as exc:  # noqa: BLE001 - isolate board failure
                        log_event(
                            logger,
                            logging.WARNING,
                            "jobs_board_scan_error",
                            owner_id=str(actor.user_id),
                            run_id=str(run.id),
                            board=board_name,
                            error_type=type(exc).__name__,
                        )
                        fetch_res = BoardFetchResult(
                            board=board_name,
                            candidates=(),
                            error=_sanitize_sync_exception(exc),
                        )

                    if fetch_res.error is not None and fetch_res.error not in board_errors:
                        board_errors.append(fetch_res.error)

                    if fetch_res.error is not None and not fetch_res.candidates:
                        board_results[board_name] = _merge_board_result(
                            board_results.get(board_name),
                            status="failed",
                            fetched=0,
                            inserted=0,
                            updated=0,
                            deduped=0,
                            error=fetch_res.error,
                        )
                    else:
                        for raw_ats_url in fetch_res.completed_ats_urls:
                            if not raw_ats_url.strip():
                                continue
                            completed_ats_urls.add(_safe_canonicalize_url(raw_ats_url))

                        single_completed_ats: str | None = None
                        if (
                            fetch_res.board == "ats"
                            and fetch_res.error is None
                            and len(fetch_res.completed_ats_urls) == 1
                        ):
                            raw_single = fetch_res.completed_ats_urls[0].strip()
                            if raw_single:
                                single_completed_ats = _safe_canonicalize_url(raw_single)

                        to_upsert: list[UpsertJobPostingData] = []
                        for cand in fetch_res.candidates:
                            built = await self._build_upsert_posting(cand, fetched_at=now)
                            if built is not None:
                                to_upsert.append(built)
                                raw_board_url = cand.ats_board_url or single_completed_ats
                                if raw_board_url:
                                    norm_board_url = _safe_canonicalize_url(raw_board_url)
                                    seen_ats_url_hashes.setdefault(norm_board_url, set()).add(
                                        built.canonical_url_hash
                                    )

                        persist_res = await self._repository.upsert_job_postings(
                            owner_id=actor.user_id,
                            postings=to_upsert,
                            dedup_window_days=self._sync_config.dedup_window_days,
                            max_age_days=resolved_max_age_days,
                        )
                        boards_completed += 1
                        fetched_count += len(fetch_res.candidates)
                        inserted_count += persist_res.inserted_count
                        updated_count += persist_res.updated_count
                        deduped_count += persist_res.deduped_count
                        board_results[board_name] = _merge_board_result(
                            board_results.get(board_name),
                            status="partial" if fetch_res.error is not None else "completed",
                            fetched=len(fetch_res.candidates),
                            inserted=persist_res.inserted_count,
                            updated=persist_res.updated_count,
                            deduped=persist_res.deduped_count,
                            error=fetch_res.error,
                            completed_ats_urls=fetch_res.completed_ats_urls,
                        )

                    await self._repository.update_sync_run_progress(
                        run_id=run.id,
                        owner_id=actor.user_id,
                        boards_total=boards_total,
                        boards_completed=boards_completed,
                        fetched_count=fetched_count,
                        inserted_count=inserted_count,
                        updated_count=updated_count,
                        deduped_count=deduped_count,
                        pruned_count=pruned_count,
                        board_results_json=board_results,
                    )

                await self._repository.mark_watch_scanned(
                    owner_id=actor.user_id,
                    watch_id=watch.id,
                    scanned_at=datetime.now(UTC),
                )

            if boards_total > 0 and boards_completed == 0 and board_errors:
                return await self._repository.fail_sync_run(
                    run_id=run.id,
                    owner_id=actor.user_id,
                    error_summary="; ".join(board_errors),
                    boards_total=boards_total,
                    boards_completed=boards_completed,
                    fetched_count=fetched_count,
                    inserted_count=inserted_count,
                    updated_count=updated_count,
                    deduped_count=deduped_count,
                    pruned_count=pruned_count,
                    board_results_json=board_results,
                )

            prune_res = await self._repository.prune_expired_postings(
                owner_id=actor.user_id,
                now=datetime.now(UTC),
                max_age_days=resolved_max_age_days,
                completed_ats_urls=sorted(completed_ats_urls),
                seen_ats_url_hashes=seen_ats_url_hashes,
            )
            pruned_count = prune_res.total_count

            final_status: Literal["completed", "partial"] = (
                "partial" if board_errors else "completed"
            )
            return await self._repository.complete_sync_run(
                run_id=run.id,
                owner_id=actor.user_id,
                status=final_status,
                boards_total=boards_total,
                boards_completed=boards_completed,
                fetched_count=fetched_count,
                inserted_count=inserted_count,
                updated_count=updated_count,
                deduped_count=deduped_count,
                pruned_count=pruned_count,
                board_results_json=board_results,
                error_summary="; ".join(board_errors) if board_errors else None,
            )
        except Exception as exc:
            log_event(
                logger,
                logging.ERROR,
                "jobs_sync_failed",
                owner_id=str(actor.user_id),
                run_id=str(run.id),
                error_type=type(exc).__name__,
            )
            return await self._repository.fail_sync_run(
                run_id=run.id,
                owner_id=actor.user_id,
                error_summary=_sanitize_sync_exception(exc),
                boards_total=boards_total,
                boards_completed=boards_completed,
                fetched_count=fetched_count,
                inserted_count=inserted_count,
                updated_count=updated_count,
                deduped_count=deduped_count,
                pruned_count=pruned_count,
                board_results_json=board_results,
            )

    async def list_postings(
        self,
        *,
        actor: ActorContext,
        filters: JobPostingFilters | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[JobPostingRecord], int]:
        """List Job Postings owned by `actor.user_id` matching optional filters."""
        return await self._repository.list_job_postings(
            owner_id=actor.user_id,
            filters=filters if filters is not None else JobPostingFilters(),
            limit=limit,
            offset=offset,
        )

    async def get_posting_facets(
        self,
        *,
        actor: ActorContext,
        status: JobPostingStatus | None = None,
        include_expired: bool = False,
    ) -> JobPostingFacets:
        """Return Owner-scoped facet counts across Job Postings."""
        return await self._repository.get_job_posting_facets(
            owner_id=actor.user_id,
            status=status,
            include_expired=include_expired,
        )

    async def get_posting(
        self,
        *,
        actor: ActorContext,
        posting_id: UUID,
    ) -> JobPostingRecord:
        """Return a single Job Posting owned by `actor.user_id` or raise 404."""
        record = await self._repository.get_job_posting(
            owner_id=actor.user_id,
            posting_id=posting_id,
        )
        if record is None:
            raise JobPostingNotFoundError("Requested Job Posting was not found.")
        return record

    async def update_posting_status(
        self,
        *,
        actor: ActorContext,
        posting_id: UUID,
        status: JobPostingStatus,
    ) -> JobPostingRecord:
        """Transition a Job Posting's lifecycle status (`new`, `saved`, `applied`, `ignored`)."""
        updated = await self._repository.update_job_posting_status(
            owner_id=actor.user_id,
            posting_id=posting_id,
            status=status,
        )
        if updated is None:
            raise JobPostingNotFoundError("Requested Job Posting was not found.")
        return updated

    async def delete_posting(self, *, actor: ActorContext, posting_id: UUID) -> None:
        """Permanently delete a Job Posting owned by `actor.user_id` or raise 404."""
        deleted = await self._repository.delete_job_posting(
            owner_id=actor.user_id,
            posting_id=posting_id,
        )
        if not deleted:
            raise JobPostingNotFoundError("Requested Job Posting was not found.")

    async def shutdown(self) -> None:
        """Cancel and await any background job scans during application shutdown."""
        if not self._background_sync_tasks:
            return
        tasks = list(self._background_sync_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
