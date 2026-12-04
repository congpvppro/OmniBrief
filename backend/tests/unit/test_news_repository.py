"""Unit and API boundary tests for SqlNewsRepository error mapping, locking, and filters."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from app.main import create_app
from app.modules.news.errors import DuplicateSourceUrlError
from app.modules.news.ports import NewSourceData
from app.modules.news.repository import SqlNewsRepository
from tests.conftest import (
    FakeDatabaseHealthChecker,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)


class _ScalarResult:
    def __init__(self, value: object = None, rows: list[object] | None = None) -> None:
        self._value = value
        self._rows = rows or []

    def scalar_one_or_none(self) -> object:
        return self._value

    def scalar_one(self) -> object:
        return self._value

    def scalars(self) -> _ScalarResult:
        return self

    def all(self) -> list[object]:
        return list(self._rows)


class _FakeBeginCtx:
    def __init__(self, session: _FakeAsyncSession) -> None:
        self._session = session

    async def __aenter__(self) -> _FakeBeginCtx:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        if exc_type is None and self._session.on_commit is not None:
            await self._session.on_commit()


class _FakeAsyncSession:
    def __init__(
        self,
        *,
        on_execute: Callable[[Any, Any], Any],
        on_flush: Callable[[], Any] | None = None,
        on_commit: Callable[[], Any] | None = None,
        on_invalidate: Callable[[], Any] | None = None,
        on_close: Callable[[], Any] | None = None,
    ) -> None:
        self._on_execute = on_execute
        self._on_flush = on_flush
        self.on_commit = on_commit
        self._on_invalidate = on_invalidate
        self._on_close = on_close
        self.added: list[object] = []

    async def __aenter__(self) -> _FakeAsyncSession:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    def begin(self) -> _FakeBeginCtx:
        return _FakeBeginCtx(self)

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def execute(self, stmt: Any, params: Any = None) -> _ScalarResult:
        result = self._on_execute(stmt, params)
        if asyncio.iscoroutine(result):
            result = await result
        if isinstance(result, _ScalarResult):
            return result
        return _ScalarResult(result)

    async def flush(self) -> None:
        if self._on_flush is not None:
            res = self._on_flush()
            if asyncio.iscoroutine(res):
                await res

    async def commit(self) -> None:
        if self.on_commit is not None:
            res = self.on_commit()
            if asyncio.iscoroutine(res):
                await res

    async def invalidate(self) -> None:
        if self._on_invalidate is not None:
            res = self._on_invalidate()
            if asyncio.iscoroutine(res):
                await res

    async def close(self) -> None:
        if self._on_close is not None:
            res = self._on_close()
            if asyncio.iscoroutine(res):
                await res


class _FakeSessionFactory:
    def __init__(self, builder: Callable[[], _FakeAsyncSession]) -> None:
        self._builder = builder

    def __call__(self) -> _FakeAsyncSession:
        return self._builder()


@pytest.mark.asyncio
async def test_create_source_integrity_error_on_flush_and_commit_maps_to_duplicate_url() -> None:
    def make_flush_error_session() -> _FakeAsyncSession:
        async def _flush() -> None:
            raise IntegrityError("INSERT INTO sources", {}, Exception("uq_sources_url"))

        return _FakeAsyncSession(
            on_execute=lambda _stmt, _params: _ScalarResult(None),
            on_flush=_flush,
        )

    repo_flush = SqlNewsRepository(_FakeSessionFactory(make_flush_error_session))  # type: ignore[arg-type]
    payload = NewSourceData(
        name="Race Feed",
        source_type="rss",
        url="https://race.example.com/feed.xml",
        category="Custom RSS",
        is_enabled=True,
        config_json={},
    )
    with pytest.raises(DuplicateSourceUrlError):
        await repo_flush.create_source(payload)

    def make_commit_error_session() -> _FakeAsyncSession:
        async def _commit() -> None:
            raise IntegrityError("COMMIT", {}, Exception("uq_sources_url"))

        return _FakeAsyncSession(
            on_execute=lambda _stmt, _params: _ScalarResult(None),
            on_commit=_commit,
        )

    repo_commit = SqlNewsRepository(_FakeSessionFactory(make_commit_error_session))  # type: ignore[arg-type]
    with pytest.raises(DuplicateSourceUrlError):
        await repo_commit.create_source(payload)


@pytest.mark.asyncio
async def test_update_source_integrity_error_maps_to_duplicate_url() -> None:
    call_count = 0

    def make_session() -> _FakeAsyncSession:
        def _execute(_stmt: Any, _params: Any) -> _ScalarResult:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return _ScalarResult(None)
            raise IntegrityError("UPDATE sources", {}, Exception("uq_sources_url"))

        return _FakeAsyncSession(on_execute=_execute)

    repo = SqlNewsRepository(_FakeSessionFactory(make_session))  # type: ignore[arg-type]
    with pytest.raises(DuplicateSourceUrlError):
        await repo.update_source(
            source_id=uuid4(),
            url="https://conflict.example.com/feed.xml",
        )


@pytest.mark.asyncio
async def test_create_source_race_returns_http_409_not_503() -> None:
    def make_session() -> _FakeAsyncSession:
        async def _flush() -> None:
            raise IntegrityError("INSERT INTO sources", {}, Exception("uq_sources_url"))

        return _FakeAsyncSession(
            on_execute=lambda _stmt, _params: _ScalarResult(None),
            on_flush=_flush,
        )

    class _StubValidator:
        async def validate(self, raw_url: str) -> str:
            return raw_url

    repo = SqlNewsRepository(_FakeSessionFactory(make_session))  # type: ignore[arg-type]
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={},
        source_url_validator=_StubValidator(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            login_resp = await cli.post(
                "/api/v1/auth/login",
                json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
            )
            assert login_resp.status_code == 200

            resp = await cli.post(
                "/api/v1/news/sources",
                json={
                    "name": "Racing Feed",
                    "url": "https://racing.example.com/feed.xml",
                    "category": "Custom RSS",
                },
            )
            assert resp.status_code == 409
            assert resp.headers["content-type"].startswith("application/problem+json")
            assert resp.json()["code"] == "DUPLICATE_SOURCE_URL"


@pytest.mark.asyncio
async def test_sync_execution_lock_unlocks_and_reraises_on_cancelled_error() -> None:
    events: list[str] = []

    def make_session() -> _FakeAsyncSession:
        def _execute(stmt: Any, _params: Any) -> _ScalarResult:
            sql = str(stmt)
            if "pg_try_advisory_lock" in sql:
                events.append("try_lock")
                return _ScalarResult(True)
            if "pg_advisory_unlock" in sql:
                events.append("unlock")
                return _ScalarResult(True)
            events.append("query_running_runs_cancelled")
            raise asyncio.CancelledError

        async def _commit() -> None:
            events.append("commit")

        async def _close() -> None:
            events.append("close")

        return _FakeAsyncSession(
            on_execute=_execute,
            on_commit=_commit,
            on_close=_close,
        )

    repo = SqlNewsRepository(_FakeSessionFactory(make_session))  # type: ignore[arg-type]

    with pytest.raises(asyncio.CancelledError):
        async with repo.sync_execution_lock(
            trigger_type="manual",
            stale_after_seconds=120.0,
        ):
            pytest.fail("Lock body should not execute whenCancelledError occurs during acquisition")

    assert events == ["try_lock", "query_running_runs_cancelled", "unlock", "commit", "close"]


@pytest.mark.asyncio
async def test_sync_execution_lock_second_cancel_during_unlock_invalidates_cleanly() -> None:
    events: list[str] = []
    unlock_started = asyncio.Event()
    unlock_finished_after_cancel = False

    def make_session() -> _FakeAsyncSession:
        async def _execute(stmt: Any, _params: Any) -> _ScalarResult:
            nonlocal unlock_finished_after_cancel
            sql = str(stmt)
            if "pg_try_advisory_lock" in sql:
                events.append("try_lock")
                return _ScalarResult(True)
            if "pg_advisory_unlock" in sql:
                events.append("unlock_started")
                unlock_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    events.append("unlock_cancelled")
                    raise
                unlock_finished_after_cancel = True
                return _ScalarResult(True)
            events.append("query_cancelled")
            raise asyncio.CancelledError

        async def _invalidate() -> None:
            events.append("invalidate")

        async def _close() -> None:
            events.append("close")

        return _FakeAsyncSession(
            on_execute=_execute,
            on_invalidate=_invalidate,
            on_close=_close,
        )

    repo = SqlNewsRepository(_FakeSessionFactory(make_session))  # type: ignore[arg-type]

    async def _run_lock() -> None:
        async with repo.sync_execution_lock(
            trigger_type="manual",
            stale_after_seconds=120.0,
        ):
            pass

    task = asyncio.create_task(_run_lock())
    await asyncio.wait_for(unlock_started.wait(), timeout=2.0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert unlock_finished_after_cancel is False
    assert events == [
        "try_lock",
        "query_cancelled",
        "unlock_started",
        "unlock_cancelled",
        "invalidate",
        "close",
    ]


@pytest.mark.asyncio
async def test_sync_execution_lock_body_cancel_plus_unlock_cancel_invalidates_cleanly() -> None:
    events: list[str] = []
    unlock_started = asyncio.Event()

    def make_session() -> _FakeAsyncSession:
        async def _execute(stmt: Any, _params: Any) -> _ScalarResult:
            sql = str(stmt)
            if "pg_try_advisory_lock" in sql:
                events.append("try_lock")
                return _ScalarResult(True)
            if "pg_advisory_unlock" in sql:
                events.append("unlock_started")
                unlock_started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    events.append("unlock_cancelled")
                    raise
                return _ScalarResult(True)
            events.append("select_running")
            return _ScalarResult(rows=[])

        async def _invalidate() -> None:
            events.append("invalidate")

        async def _close() -> None:
            events.append("close")

        return _FakeAsyncSession(
            on_execute=_execute,
            on_invalidate=_invalidate,
            on_close=_close,
        )

    repo = SqlNewsRepository(_FakeSessionFactory(make_session))  # type: ignore[arg-type]

    async def _run_lock() -> None:
        async with repo.sync_execution_lock(
            trigger_type="manual",
            stale_after_seconds=120.0,
        ):
            events.append("entered_body")
            raise asyncio.CancelledError

    task = asyncio.create_task(_run_lock())
    await asyncio.wait_for(unlock_started.wait(), timeout=2.0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert events == [
        "try_lock",
        "select_running",
        "entered_body",
        "unlock_started",
        "unlock_cancelled",
        "invalidate",
        "close",
    ]


@pytest.mark.asyncio
async def test_sql_list_articles_for_window_other_category_includes_orphaned_sources() -> None:
    executed_sql: list[str] = []

    def make_session() -> _FakeAsyncSession:
        def _execute(stmt: Any, _params: Any) -> _ScalarResult:
            compiled = str(
                stmt.compile(
                    dialect=postgresql.dialect(),  # type: ignore[no-untyped-call]
                    compile_kwargs={"literal_binds": True},
                )
            )
            executed_sql.append(compiled)
            if "count(" in compiled.lower():
                return _ScalarResult(0)
            return _ScalarResult(rows=[])

        return _FakeAsyncSession(on_execute=_execute)

    repo = SqlNewsRepository(_FakeSessionFactory(make_session))  # type: ignore[arg-type]
    now = datetime.now(UTC)
    await repo.list_articles_for_window(
        start_utc=now - timedelta(days=1),
        end_utc=now,
        limit=20,
        offset=0,
        category="Other",
    )

    assert len(executed_sql) == 2
    assert "news_articles.source_id IS NULL" in executed_sql[0]
    assert "sources.category = 'Other'" in executed_sql[0]

    executed_sql.clear()
    await repo.list_articles_for_window(
        start_utc=now - timedelta(days=1),
        end_utc=now,
        limit=20,
        offset=0,
        category="AI Labs",
    )
    assert len(executed_sql) == 2
    assert "news_articles.source_id IS NULL" not in executed_sql[0]
    assert "sources.category = 'AI Labs'" in executed_sql[0]
