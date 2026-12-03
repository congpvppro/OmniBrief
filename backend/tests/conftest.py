"""Shared pytest helpers and fakes for OmniBrief backend tests."""

from __future__ import annotations

from uuid import UUID

from pydantic import SecretStr

from app.core.config import Settings
from app.infrastructure.database.session import DatabaseHealthStatus

DEFAULT_TEST_OWNER_ID = UUID("00000000-0000-0000-0000-000000000001")


def make_test_settings(**overrides: object) -> Settings:
    """Build deterministic Settings for tests without reading any `.env` file."""
    defaults: dict[str, object] = {
        "_env_file": None,
        "env": "test",
        "cors_origins": "http://localhost:5173",
        "database_url": SecretStr(
            "postgresql+asyncpg://omnibrief:test@localhost:5432/omnibrief_test"
        ),
        "owner_id": DEFAULT_TEST_OWNER_ID,
        "owner_email": "owner@omnibrief.local",
        "owner_password": SecretStr("correct-horse-battery-staple"),
        "secret_key": SecretStr("test-secret-key-at-least-32-bytes-long!!"),
        "session_cookie_name": "omnibrief_session",
        "session_ttl_seconds": 3600,
        "session_cookie_secure": False,
        "dev_auto_login": False,
        "timezone": "Asia/Ho_Chi_Minh",
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


class FakeDatabaseHealthChecker:
    """Injectable fake at the DB health port to simulate live/unhealthy PostgreSQL states."""

    def __init__(
        self,
        *,
        ok: bool = True,
        pgvector_enabled: bool = True,
        error: Exception | None = None,
    ) -> None:
        self._ok = ok
        self._pgvector_enabled = pgvector_enabled
        self._error = error

    async def check(self) -> DatabaseHealthStatus:
        if self._error is not None:
            raise self._error
        return DatabaseHealthStatus(ok=self._ok, pgvector_enabled=self._pgvector_enabled)
