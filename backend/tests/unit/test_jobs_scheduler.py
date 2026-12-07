"""Unit tests for Settings job scheduler defaults and JobsSyncScheduler."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.main import create_app
from app.modules.jobs.ports import (
    JobSyncExecutionResult,
    JobSyncRunRecord,
    JobWatchRecord,
    RawJobCandidate,
)
from app.modules.jobs.service import JobsService, JobsSyncConfig
from app.workers.jobs_scheduler import JobsSyncScheduler
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    FakeJobSourceAdapter,
    InMemoryEmailRepository,
    InMemoryJobRepository,
    InMemoryNewsRepository,
    make_test_email_settings,
    make_test_embedding_settings,
    make_test_gmail_oauth_settings,
    make_test_jev_settings,
    make_test_llm_settings,
    make_test_settings,
)


def test_settings_expose_6h_jobs_scheduler_defaults() -> None:
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("postgresql+asyncpg://u:p@localhost:5432/db"),
        owner_password=SecretStr("correct-horse-battery-staple"),
        secret_key=SecretStr("test-secret-key-at-least-32-bytes-long!!"),
    )
    assert settings.jobs_sync_interval_minutes == 360
    assert settings.jobs_scheduler_enabled is True

    test_defaults = make_test_settings()
    assert test_defaults.jobs_sync_interval_minutes == 360
    assert test_defaults.jobs_scheduler_enabled is False


class _StubJobsService:
    def __init__(
        self,
        *,
        watches: list[JobWatchRecord] | None = None,
        error: Exception | None = None,
        delay_seconds: float = 0.0,
        already_running: bool = False,
    ) -> None:
        self.watches = watches or []
        self.list_watches_calls: list[str] = []
        self.sync_calls: list[tuple[str, str, bool]] = []
        self._error = error
        self._delay_seconds = delay_seconds
        self._already_running = already_running

    async def list_watches(self, *, actor: object) -> list[JobWatchRecord]:
        self.list_watches_calls.append(str(getattr(actor, "user_id", "")))
        return list(self.watches)

    async def trigger_sync(
        self,
        *,
        actor: object,
        watch_id: object = None,
        trigger_type: str = "manual",
        background: bool = False,
    ) -> JobSyncExecutionResult:
        _ = watch_id
        self.sync_calls.append((str(getattr(actor, "user_id", "")), trigger_type, background))
        if self._delay_seconds > 0:
            await asyncio.sleep(self._delay_seconds)
        if self._error is not None:
            raise self._error
        now = datetime.now(UTC)
        return JobSyncExecutionResult(
            run=JobSyncRunRecord(
                id=uuid4(),
                owner_id=DEFAULT_TEST_OWNER_ID,
                trigger_type="scheduled",
                status="running" if self._already_running else "completed",
                boards_total=2,
                boards_completed=0 if self._already_running else 2,
                fetched_count=0 if self._already_running else 3,
                inserted_count=0 if self._already_running else 2,
                updated_count=0,
                deduped_count=0,
                pruned_count=0,
                board_results_json={},
                started_at=now,
                finished_at=None if self._already_running else now,
                error_summary=None,
            ),
            already_running=self._already_running,
        )


def _make_watch(*, is_enabled: bool) -> JobWatchRecord:
    now = datetime.now(UTC)
    return JobWatchRecord(
        id=uuid4(),
        owner_id=DEFAULT_TEST_OWNER_ID,
        name="AI Vietnam",
        keywords=("AI Engineer",),
        location="Ho Chi Minh City",
        country="Vietnam",
        include_remote=True,
        enabled_boards=("linkedin",),
        ats_urls=(),
        results_per_board=25,
        max_age_days=21,
        is_enabled=is_enabled,
        last_scanned_at=None,
        created_at=now,
        updated_at=now,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "watches",
    [
        [],
        [_make_watch(is_enabled=False)],
    ],
)
async def test_jobs_scheduler_skips_when_no_enabled_watches_without_warnings_or_errors(
    watches: list[JobWatchRecord],
    caplog: pytest.LogCaptureFixture,
) -> None:
    service = _StubJobsService(watches=watches)
    scheduler = JobsSyncScheduler(
        jobs_service=service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=360 * 60,
        run_timeout_seconds=5.0,
    )

    jobs_logger = logging.getLogger("omnibrief.workers.jobs_scheduler")
    jobs_logger.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.INFO, logger="omnibrief.workers.jobs_scheduler"):
            result = await scheduler.run_once()
    finally:
        jobs_logger.removeHandler(caplog.handler)

    assert result is None
    assert service.list_watches_calls == [str(DEFAULT_TEST_OWNER_ID)]
    assert service.sync_calls == []
    assert any(
        rec.levelno == logging.INFO and "jobs_scheduler_tick_skipped" in rec.getMessage()
        for rec in caplog.records
    )
    high_severity = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
    assert high_severity == []


@pytest.mark.asyncio
async def test_jobs_scheduler_run_once_executes_scheduled_sync_and_survives_errors() -> None:
    enabled_watch = _make_watch(is_enabled=True)
    service = _StubJobsService(watches=[enabled_watch])
    scheduler = JobsSyncScheduler(
        jobs_service=service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=360 * 60,
        run_timeout_seconds=5.0,
    )

    result = await scheduler.run_once()
    assert result is not None
    assert result.run.trigger_type == "scheduled"
    assert result.already_running is False
    assert service.sync_calls == [(str(DEFAULT_TEST_OWNER_ID), "scheduled", False)]

    locked_service = _StubJobsService(watches=[enabled_watch], already_running=True)
    locked_scheduler = JobsSyncScheduler(
        jobs_service=locked_service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=360 * 60,
        run_timeout_seconds=5.0,
    )
    locked_result = await locked_scheduler.run_once()
    assert locked_result is not None
    assert locked_result.already_running is True

    failing_service = _StubJobsService(
        watches=[enabled_watch],
        error=RuntimeError("transient board failure"),
    )
    failing_scheduler = JobsSyncScheduler(
        jobs_service=failing_service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=360 * 60,
        run_timeout_seconds=5.0,
    )
    assert await failing_scheduler.run_once() is None
    assert len(failing_service.sync_calls) == 1


@pytest.mark.asyncio
async def test_jobs_scheduler_enforces_bounded_run_timeout() -> None:
    slow_service = _StubJobsService(watches=[_make_watch(is_enabled=True)], delay_seconds=5.0)
    scheduler = JobsSyncScheduler(
        jobs_service=slow_service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=60.0,
        run_timeout_seconds=0.05,
    )

    result = await scheduler.run_once()
    assert result is None
    assert len(slow_service.sync_calls) == 1


@pytest.mark.asyncio
async def test_jobs_scheduler_ticks_periodically_and_stops_cleanly() -> None:
    service = _StubJobsService(watches=[_make_watch(is_enabled=True)])
    scheduler = JobsSyncScheduler(
        jobs_service=service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=0.02,
        initial_delay_seconds=0.01,
        run_timeout_seconds=1.0,
        shutdown_timeout_seconds=0.5,
    )

    scheduler.start()
    scheduler.start()  # idempotent
    assert scheduler.is_running is True
    await asyncio.sleep(0.08)
    await scheduler.stop()
    await scheduler.stop()  # idempotent
    assert scheduler.is_running is False

    count_after_stop = len(service.sync_calls)
    assert count_after_stop >= 2
    await asyncio.sleep(0.05)
    assert len(service.sync_calls) == count_after_stop


@pytest.mark.asyncio
async def test_fastapi_lifespan_starts_and_stops_jobs_scheduler_when_enabled() -> None:
    class _SpyScheduler:
        def __init__(self) -> None:
            self.started = False
            self.stopped = False

        def start(self) -> None:
            self.started = True

        async def stop(self) -> None:
            self.stopped = True

    spy = _SpyScheduler()
    app = create_app(
        settings=make_test_settings(jobs_scheduler_enabled=True),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        news_fetchers={},
        email_repository=InMemoryEmailRepository(),
        job_repository=InMemoryJobRepository(),
        job_adapters={},
        jobs_scheduler=spy,  # type: ignore[arg-type]
    )

    async with app.router.lifespan_context(app):
        assert app.state.container.jobs_scheduler is spy
        assert spy.started is True
        assert spy.stopped is False
    assert spy.stopped is True


@pytest.mark.asyncio
async def test_jobs_scheduler_runs_scheduled_sync_with_real_service_and_respects_lock() -> None:
    repo = InMemoryJobRepository()
    now = datetime.now(UTC)
    adapter = FakeJobSourceAdapter(
        board_name="linkedin",
        candidates=[
            RawJobCandidate(
                board="linkedin",
                external_id="sched-li-1",
                apply_url="https://vn.linkedin.com/jobs/view/sched-1",
                title="AI Platform Engineer",
                company="OmniTech",
                location_raw="Ho Chi Minh City",
                country="Vietnam",
                description_raw="<p>Build distributed AI pipelines.</p>",
                posted_at=now,
                source_tags=("Python", "PyTorch"),
            )
        ],
    )
    service = JobsService(
        repository=repo,
        adapters={"linkedin": adapter},
        sync_config=JobsSyncConfig(results_per_board=20, max_age_days=21, dedup_window_days=30),
    )
    scheduler = JobsSyncScheduler(
        jobs_service=service,
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=360 * 60,
        run_timeout_seconds=5.0,
    )

    # No watches -> skips cleanly.
    assert await scheduler.run_once() is None
    assert repo.sync_runs == []

    # Disabled watch -> skips cleanly.
    from app.core.actor import ActorContext

    actor = ActorContext(
        user_id=DEFAULT_TEST_OWNER_ID,
        email="owner@omnibrief.local",
        auth_mode="cookie",
    )
    watch = await service.create_watch(
        actor=actor,
        name="AI Watch",
        keywords=["AI"],
        enabled_boards=["linkedin"],
        is_enabled=False,
    )
    assert await scheduler.run_once() is None
    assert repo.sync_runs == []

    # Enable watch -> executes scheduled sync.
    await service.update_watch(actor=actor, watch_id=watch.id, is_enabled=True)
    res = await scheduler.run_once()
    assert res is not None
    assert res.run.trigger_type == "scheduled"
    assert res.run.status == "completed"
    assert res.run.inserted_count == 1

    # Respects single-run DB sync lock when another scan is active.
    async with repo.sync_execution_lock(
        owner_id=DEFAULT_TEST_OWNER_ID,
        trigger_type="manual",
        boards_total=1,
        stale_after_seconds=600.0,
    ):
        locked = await scheduler.run_once()
        assert locked is not None
        assert locked.already_running is True

    await service.shutdown()
