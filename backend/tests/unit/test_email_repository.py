"""Unit tests for SqlEmailRepository SQL aggregation and bounded queries."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.email.repository import SqlEmailRepository


class _FakeResult:
    def __init__(
        self,
        *,
        one_row: tuple[Any, ...] | None = None,
        scalar_value: Any = None,
        all_rows: list[Any] | None = None,
    ) -> None:
        self._one_row = one_row
        self._scalar_value = scalar_value
        self._all_rows = all_rows or []

    def one(self) -> Any:
        assert self._one_row is not None
        return self._one_row

    def scalars(self) -> _FakeResult:
        return self

    def all(self) -> list[Any]:
        return list(self._all_rows)


class _FakeBeginCtx:
    async def __aenter__(self) -> _FakeBeginCtx:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None


class _FakeAsyncSession:
    def __init__(self, on_execute: Callable[[Any], _FakeResult]) -> None:
        self._on_execute = on_execute

    async def __aenter__(self) -> _FakeAsyncSession:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    def begin(self) -> _FakeBeginCtx:
        return _FakeBeginCtx()

    async def execute(self, stmt: Any, params: Any = None) -> _FakeResult:
        _ = params
        return self._on_execute(stmt)

    async def scalar(self, stmt: Any, params: Any = None) -> Any:
        _ = params
        return self._on_execute(stmt)._scalar_value

    async def scalars(self, stmt: Any, params: Any = None) -> _FakeResult:
        _ = params
        return self._on_execute(stmt)


def _compile_pg(stmt: Any) -> str:
    dialect_factory: Any = postgresql.dialect
    return str(stmt.compile(dialect=dialect_factory()))


@pytest.mark.asyncio
async def test_get_email_stats_uses_sql_aggregation_without_loading_rows() -> None:
    owner_id = uuid4()
    compiled_sql: list[str] = []

    def _on_execute(stmt: Any) -> _FakeResult:
        sql = _compile_pg(stmt)
        compiled_sql.append(sql)
        if "count(" in sql.lower() and "sum(" in sql.lower():
            # (needs_reply, updates, promo, sales, spam, pending, done, cls, corr, jev, llm)
            return _FakeResult(one_row=(2, 3, 1, 0, 0, 1, 4, 9, 2, 1200, 500))
        return _FakeResult(scalar_value=None)

    repo = SqlEmailRepository(lambda: _FakeAsyncSession(_on_execute))  # type: ignore[arg-type]
    stats = await repo.get_email_stats(owner_id=owner_id)

    assert stats.needs_reply == 2
    assert stats.updates == 3
    assert stats.promotional == 1
    assert stats.sales == 0
    assert stats.spam == 0
    assert stats.pending == 1
    assert stats.done == 4
    assert stats.classified == 9
    assert stats.corrected == 2
    assert stats.agreement == pytest.approx(round((9 - 2) / 9, 4))
    assert stats.total_input_tokens == 1700

    # Must run 1 aggregate query + 2 single-row queries (latest sync run & triage state).
    assert len(compiled_sql) == 3
    agg_sql = compiled_sql[0].lower()
    assert "distinct on" in agg_sql
    assert "count(" in agg_sql
    assert "sum(" in agg_sql
    assert "emails.owner_id" in agg_sql


@pytest.mark.asyncio
async def test_get_email_thread_applies_explicit_limit_bound() -> None:
    owner_id = uuid4()
    compiled_sql: list[str] = []

    def _on_execute(stmt: Any) -> _FakeResult:
        compiled_sql.append(_compile_pg(stmt))
        return _FakeResult(all_rows=[])

    repo = SqlEmailRepository(lambda: _FakeAsyncSession(_on_execute))  # type: ignore[arg-type]
    result = await repo.get_email_thread(owner_id=owner_id, thread_id="th-1", limit=9999)
    assert result == []
    assert len(compiled_sql) == 1
    sql_lower = compiled_sql[0].lower()
    assert "order by emails.received_at asc" in sql_lower
    assert " limit " in sql_lower


@pytest.mark.asyncio
async def test_mark_tray_handled_uses_bounded_sql_insert_select() -> None:
    owner_id = uuid4()
    expected_ids = [uuid4(), uuid4()]
    compiled_sql: list[str] = []

    def _on_execute(stmt: Any) -> _FakeResult:
        compiled_sql.append(_compile_pg(stmt))
        return _FakeResult(all_rows=expected_ids)

    repo = SqlEmailRepository(lambda: _FakeAsyncSession(_on_execute))  # type: ignore[arg-type]
    affected = await repo.mark_tray_handled(
        owner_id=owner_id,
        tray="promotional",
        created_at=datetime.now(UTC),
    )
    assert affected == tuple(expected_ids)
    assert len(compiled_sql) == 1
    sql_lower = compiled_sql[0].lower()
    assert "insert into email_feedback" in sql_lower
    assert "select emails.id" in sql_lower
    assert " limit " in sql_lower
    assert "returning email_feedback.email_id" in sql_lower
