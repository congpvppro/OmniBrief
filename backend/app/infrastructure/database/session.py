"""Async SQLAlchemy engine, session factory, and readiness probe."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


@dataclass(frozen=True)
class DatabaseHealthStatus:
    """Result of checking database connectivity and pgvector extension presence."""

    ok: bool
    pgvector_enabled: bool


class DatabaseHealthChecker(Protocol):
    """Port for checking database readiness without coupling routes to SQLAlchemy."""

    async def check(self) -> DatabaseHealthStatus: ...


class DatabaseManager:
    """Process-scoped async engine and session factory managed inside app lifespan."""

    def __init__(
        self,
        *,
        database_url: str,
        pool_size: int = 10,
        max_overflow: int = 5,
        health_timeout_seconds: float = 3.0,
    ) -> None:
        self._engine: AsyncEngine = create_async_engine(
            database_url,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_pre_ping=True,
        )
        self._session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self._engine,
            expire_on_commit=False,
        )
        self._health_timeout_seconds = health_timeout_seconds

    @property
    def engine(self) -> AsyncEngine:
        return self._engine

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        return self._session_factory

    async def check(self) -> DatabaseHealthStatus:
        """Verify PostgreSQL responds and the `vector` extension is installed."""

        async def _probe() -> DatabaseHealthStatus:
            async with self._engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
                pgvector_enabled = bool(
                    await conn.scalar(
                        text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
                    )
                )
            return DatabaseHealthStatus(ok=True, pgvector_enabled=pgvector_enabled)

        return await asyncio.wait_for(_probe(), timeout=self._health_timeout_seconds)

    async def dispose(self) -> None:
        await self._engine.dispose()
