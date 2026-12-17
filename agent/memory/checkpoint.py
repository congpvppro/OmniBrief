"""LangGraph checkpoint helpers (`PostgresSaver` for production, `MemorySaver` for tests)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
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


class ThreadSafePostgresSaver(BaseCheckpointSaver[str]):
    """Async-compatible wrapper around sync `PostgresSaver` safe on Windows ProactorEventLoop."""

    def __init__(self, inner: Any) -> None:
        super().__init__(serde=inner.serde)
        self._inner = inner
        self._lock = asyncio.Lock()

    def get_tuple(self, config: Any) -> CheckpointTuple | None:
        res: CheckpointTuple | None = self._inner.get_tuple(config)
        return res

    def list(
        self,
        config: Any | None,
        *,
        filter: dict[str, Any] | None = None,
        before: Any | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        yield from self._inner.list(config, filter=filter, before=before, limit=limit)

    def put(
        self,
        config: Any,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> Any:
        return self._inner.put(config, checkpoint, metadata, new_versions)

    def put_writes(
        self,
        config: Any,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        self._inner.put_writes(config, writes, task_id, task_path=task_path)

    def delete_thread(self, thread_id: str) -> None:
        self._inner.delete_thread(thread_id)

    def get_next_version(self, current: str | None, channel: None) -> str:
        nxt: str = self._inner.get_next_version(current, channel)
        return nxt

    async def aget_tuple(self, config: Any) -> CheckpointTuple | None:
        async with self._lock:
            res: CheckpointTuple | None = await asyncio.to_thread(self._inner.get_tuple, config)
            return res

    async def alist(
        self,
        config: Any | None,
        *,
        filter: dict[str, Any] | None = None,
        before: Any | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        async with self._lock:
            items: list[CheckpointTuple] = await asyncio.to_thread(
                lambda: list(self._inner.list(config, filter=filter, before=before, limit=limit))
            )
        for item in items:
            yield item

    async def aput(
        self,
        config: Any,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> Any:
        async with self._lock:
            return await asyncio.to_thread(
                self._inner.put, config, checkpoint, metadata, new_versions
            )

    async def aput_writes(
        self,
        config: Any,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        async with self._lock:
            await asyncio.to_thread(
                self._inner.put_writes,
                config,
                writes,
                task_id,
                task_path=task_path,
            )

    async def adelete_thread(self, thread_id: str) -> None:
        async with self._lock:
            await asyncio.to_thread(self._inner.delete_thread, thread_id)


@asynccontextmanager
async def open_postgres_checkpointer(database_url: str) -> AsyncIterator[Any]:
    """Open and initialize a durable LangGraph `PostgresSaver` safe on Windows & Linux."""
    from langgraph.checkpoint.postgres import PostgresSaver

    pg_url = to_psycopg_url(database_url)
    with PostgresSaver.from_conn_string(pg_url) as sync_saver:
        await asyncio.to_thread(sync_saver.setup)
        yield ThreadSafePostgresSaver(sync_saver)
