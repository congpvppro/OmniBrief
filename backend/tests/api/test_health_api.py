"""HTTP API tests for liveness and readiness health endpoints."""

from __future__ import annotations

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from tests.conftest import (
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)


def _health_app(checker: FakeDatabaseHealthChecker) -> FastAPI:
    return create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=checker,
        news_repository=InMemoryNewsRepository(),
        news_fetchers={},
    )


async def test_health_live_returns_ok_and_trace_id() -> None:
    app = _health_app(FakeDatabaseHealthChecker(ok=True, pgvector_enabled=True))

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            response = await client.get("/api/v1/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "omnibrief-api"}
    assert response.headers.get("X-Trace-Id")


async def test_health_ready_returns_200_when_database_and_pgvector_are_ready() -> None:
    app = _health_app(FakeDatabaseHealthChecker(ok=True, pgvector_enabled=True))

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            response = await client.get("/api/v1/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "database": "ok",
        "pgvector": True,
    }


async def test_health_ready_returns_503_problem_details_when_database_fails() -> None:
    app = _health_app(
        FakeDatabaseHealthChecker(
            error=RuntimeError("secret-internal-dsn: postgresql://user:supersecret@db:5432/app")
        )
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            response = await client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["status"] == 503
    assert body["code"] == "DATABASE_UNAVAILABLE"
    assert body["type"]
    assert body["title"]
    assert body["trace_id"]
    assert "supersecret" not in response.text


async def test_health_ready_returns_503_problem_details_when_pgvector_missing() -> None:
    app = _health_app(FakeDatabaseHealthChecker(ok=True, pgvector_enabled=False))

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as client:
            response = await client.get("/api/v1/health/ready")

    assert response.status_code == 503
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["code"] == "DATABASE_UNAVAILABLE"
    assert "pgvector" in body["detail"].lower()
