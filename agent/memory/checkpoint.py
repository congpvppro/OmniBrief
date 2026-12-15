"""LangGraph checkpoint helpers (`PostgresSaver` for production, `MemorySaver` for tests)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.memory import MemorySaver


def to_psycopg_url(raw_url: str) -> str:
    """Convert SQLAlchemy asyncpg URLs to libpq/psycopg `postgresql://` format."""
    cleaned = raw_url.strip()
    if cleaned.startswith("postgresql+asyncpg://"):
        return "postgresql://" + cleaned[len("postgresql+asyncpg://") :]
    if cleaned.startswith("postgresql+psycopg://"):
        return "postgresql://" + cleaned[len("postgresql+psycopg://") :]
    return cleaned


def create_memory_checkpointer() -> MemorySaver:
    """Return an in-process LangGraph `MemorySaver` checkpointer."""
    return MemorySaver()


@asynccontextmanager
async def open_postgres_checkpointer(database_url: str) -> AsyncIterator[Any]:
    """Open and initialize a durable LangGraph `AsyncPostgresSaver` against PostgreSQL."""
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    pg_url = to_psycopg_url(database_url)
    async with AsyncPostgresSaver.from_conn_string(pg_url) as saver:
        await saver.setup()
        yield saver
