"""Unit tests for Settings scheduler/retention defaults and NewsSyncScheduler."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.main import create_app
from app.modules.news.ports import IngestionRunRecord, SyncExecutionResult
from app.workers.news_scheduler import NewsSyncScheduler
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)


def test_settings_expose_3h_scheduler_and_180_day_retention_defaults() -> None:
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("postgresql+asyncpg://u:p@localhost:5432/db"),
        owner_password=SecretStr("correct-horse-battery-staple"),
        secret_key=SecretStr("test-secret-key-at-least-32-bytes-long!!"),
    )
    assert settings.news_sync_interval_minutes == 180
    assert settings.news_retention_days == 180
    assert settings.news_scheduler_enabled is True

    test_defaults = make_test_settings()
    assert test_defaults.news_sync_interval_minutes == 180
    assert test_defaults.news_retention_days == 180
    assert test_defaults.news_scheduler_enabled is False


class _StubNewsService:
    def __init__(self, *, error: Exception | None = None, delay_seconds: float = 0.0) -> None:
        self.calls: list[tuple[str, str]] = []
        self._error = error
        self._delay_seconds = delay_seconds

    async def sync_sources(self, *, actor: object, trigger_type: str) -> SyncExecutionResult:
        self.calls.append((str(getattr(actor, "user_id", "")), trigger_type))
        if self._delay_seconds > 0:
            await asyncio.sleep(self._delay_seconds)
        if self._error is not None:
            raise self._error
        now = datetime.now(UTC)
        return SyncExecutionResult(
            run=IngestionRunRecord(
                id=uuid4(),
                trigger_type=trigger_type,
                status="completed",
                fetched_count=2,
                deduplicated_count=0,
                curated_count=2,
                dropped_count=0,
                failed_count=0,
                error_summary=None,
                started_at=now,
                finished_at=now,
            ),
            already_running=False,
        )


@pytest.mark.asyncio
async def test_scheduler_run_once_executes_scheduled_sync_and_survives_errors() -> None:
    service = _StubNewsService()
    scheduler = NewsSyncScheduler(
        news_service=service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=180 * 60,
        run_timeout_seconds=5.0,
    )

    result = await scheduler.run_once()
    assert result is not None
    assert result.run.trigger_type == "scheduled"
    assert service.calls == [(str(DEFAULT_TEST_OWNER_ID), "scheduled")]

    failing_service = _StubNewsService(error=RuntimeError("transient failure"))
    failing_scheduler = NewsSyncScheduler(
        news_service=failing_service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=180 * 60,
        run_timeout_seconds=5.0,
    )
    assert await failing_scheduler.run_once() is None
    assert len(failing_service.calls) == 1


@pytest.mark.asyncio
async def test_scheduler_enforces_bounded_run_timeout() -> None:
    slow_service = _StubNewsService(delay_seconds=5.0)
    scheduler = NewsSyncScheduler(
        news_service=slow_service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=60.0,
        run_timeout_seconds=0.05,
    )

    result = await scheduler.run_once()
    assert result is None
    assert len(slow_service.calls) == 1


@pytest.mark.asyncio
async def test_scheduler_ticks_periodically_and_stops_cleanly() -> None:
    service = _StubNewsService()
    scheduler = NewsSyncScheduler(
        news_service=service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=0.02,
        initial_delay_seconds=0.01,
        run_timeout_seconds=1.0,
        shutdown_timeout_seconds=0.5,
    )

    scheduler.start()
    scheduler.start()  # idempotent
    await asyncio.sleep(0.08)
    await scheduler.stop()
    await scheduler.stop()  # idempotent

    count_after_stop = len(service.calls)
    assert count_after_stop >= 2
    await asyncio.sleep(0.05)
    assert len(service.calls) == count_after_stop


@pytest.mark.asyncio
async def test_fastapi_lifespan_starts_and_stops_scheduler_when_enabled() -> None:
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
        settings=make_test_settings(news_scheduler_enabled=True),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        news_fetchers={},
        news_scheduler=spy,  # type: ignore[arg-type]
    )

    async with app.router.lifespan_context(app):
        assert spy.started is True
        assert spy.stopped is False
    assert spy.stopped is True
