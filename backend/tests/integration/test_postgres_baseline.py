"""Real PostgreSQL 16 + pgvector integration tests gated by TEST_DATABASE_URL."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.main import create_app
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)

_TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "").strip()
_BACKEND_DIR = Path(__file__).resolve().parents[2]


def _normalize_asyncpg_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url


@pytest.mark.skipif(
    not _TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL not set; requires PostgreSQL 16 + pgvector",
)
async def test_alembic_baseline_readiness_and_auth_against_real_postgres() -> None:
    async_url = _normalize_asyncpg_url(_TEST_DATABASE_URL)

    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", async_url)
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")

    settings = make_test_settings(database_url=SecretStr(async_url))
    app = create_app(
        settings=settings,
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            ready_resp = await cli.get("/api/v1/health/ready")
            assert ready_resp.status_code == 200
            assert ready_resp.json() == {
                "status": "ready",
                "database": "ok",
                "pgvector": True,
            }

            unauth_resp = await cli.get("/api/v1/auth/me")
            assert unauth_resp.status_code == 401
            assert unauth_resp.headers["content-type"].startswith("application/problem+json")
            assert unauth_resp.json()["code"] == "AUTH_REQUIRED"

            login_resp = await cli.post(
                "/api/v1/auth/login",
                json={
                    "email": "owner@omnibrief.local",
                    "password": "correct-horse-battery-staple",
                },
            )
            assert login_resp.status_code == 200

            me_resp = await cli.get("/api/v1/auth/me")
            assert me_resp.status_code == 200
            assert me_resp.json()["user_id"] == str(DEFAULT_TEST_OWNER_ID)

            logout_resp = await cli.post("/api/v1/auth/logout")
            assert logout_resp.status_code == 200

            after_logout = await cli.get("/api/v1/auth/me")
            assert after_logout.status_code == 401
