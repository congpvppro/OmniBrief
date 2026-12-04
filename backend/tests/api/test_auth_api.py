"""HTTP API tests for Owner authentication, session cookies, and ActorContext."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.core.config import Settings
from app.main import create_app
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)


def _auth_app(settings: Settings | None = None) -> FastAPI:
    return create_app(
        settings=settings if settings is not None else make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        news_fetchers={},
    )


def _build_client(app: object) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="http://localhost",
    )


async def test_protected_me_requires_authentication_and_returns_problem_details() -> None:
    app = _auth_app(make_test_settings(dev_auto_login=False))

    async with app.router.lifespan_context(app):
        async with _build_client(app) as client:
            response = await client.get("/api/v1/auth/me")

    assert response.status_code == 401
    assert response.headers["content-type"].startswith("application/problem+json")
    body = response.json()
    assert body["status"] == 401
    assert body["code"] == "AUTH_REQUIRED"
    assert body["trace_id"]


async def test_owner_login_rejects_invalid_credentials_without_setting_cookie() -> None:
    app = _auth_app()

    async with app.router.lifespan_context(app):
        async with _build_client(app) as client:
            wrong_password = await client.post(
                "/api/v1/auth/login",
                json={"email": "owner@omnibrief.local", "password": "wrong-password"},
            )
            wrong_email = await client.post(
                "/api/v1/auth/login",
                json={"email": "other@omnibrief.local", "password": "correct-horse-battery-staple"},
            )

    for resp in (wrong_password, wrong_email):
        assert resp.status_code == 401
        assert resp.headers["content-type"].startswith("application/problem+json")
        assert resp.json()["code"] == "INVALID_CREDENTIALS"
        assert "set-cookie" not in resp.headers


async def test_owner_login_sets_signed_httponly_cookie_and_logout_clears_it() -> None:
    app = _auth_app()

    async with app.router.lifespan_context(app):
        async with _build_client(app) as client:
            login_resp = await client.post(
                "/api/v1/auth/login",
                json={
                    "email": "  OWNER@omnibrief.local ",
                    "password": "correct-horse-battery-staple",
                },
            )
            assert login_resp.status_code == 200
            assert login_resp.json() == {
                "user_id": str(DEFAULT_TEST_OWNER_ID),
                "email": "owner@omnibrief.local",
                "auth_mode": "cookie",
            }

            set_cookie = login_resp.headers.get("set-cookie", "")
            assert "omnibrief_session=" in set_cookie
            assert "httponly" in set_cookie.lower()
            assert "samesite=lax" in set_cookie.lower()

            me_resp = await client.get("/api/v1/auth/me")
            assert me_resp.status_code == 200
            assert me_resp.json() == {
                "user_id": str(DEFAULT_TEST_OWNER_ID),
                "email": "owner@omnibrief.local",
                "auth_mode": "cookie",
            }

            logout_resp = await client.post("/api/v1/auth/logout")
            assert logout_resp.status_code == 200
            assert "max-age=0" in logout_resp.headers.get("set-cookie", "").lower()

            after_logout = await client.get("/api/v1/auth/me")
            assert after_logout.status_code == 401
            assert after_logout.json()["code"] == "AUTH_REQUIRED"


async def test_tampered_or_expired_session_cookie_is_rejected() -> None:
    settings = make_test_settings()
    app = _auth_app(settings)

    expired_token = jwt.encode(
        {
            "sub": str(DEFAULT_TEST_OWNER_ID),
            "email": "owner@omnibrief.local",
            "iss": "omnibrief",
            "aud": "omnibrief-web",
            "iat": datetime.now(UTC) - timedelta(hours=2),
            "exp": datetime.now(UTC) - timedelta(hours=1),
        },
        settings.secret_key.get_secret_value(),
        algorithm="HS256",
    )

    async with app.router.lifespan_context(app):
        async with _build_client(app) as client:
            tampered_resp = await client.get(
                "/api/v1/auth/me",
                headers={"Cookie": "omnibrief_session=tampered.jwt.token"},
            )
            expired_resp = await client.get(
                "/api/v1/auth/me",
                headers={"Cookie": f"omnibrief_session={expired_token}"},
            )

    for resp in (tampered_resp, expired_resp):
        assert resp.status_code == 401
        assert resp.headers["content-type"].startswith("application/problem+json")
        assert resp.json()["code"] == "AUTH_REQUIRED"


async def test_dev_auto_login_only_allows_direct_localhost_requests() -> None:
    settings = make_test_settings(env="development", dev_auto_login=True)
    app = _auth_app(settings)

    async with app.router.lifespan_context(app):
        async with _build_client(app) as client:
            local_resp = await client.get("/api/v1/auth/me", headers={"Host": "localhost:5173"})
            docker_proxy_resp = await client.get(
                "/api/v1/auth/me",
                headers={"Host": "localhost:5173", "X-Forwarded-For": "172.18.0.1"},
            )
            non_local_host = await client.get(
                "/api/v1/auth/me",
                headers={"Host": "omnibrief.example.com"},
            )
            forwarded_resp = await client.get(
                "/api/v1/auth/me",
                headers={"Host": "localhost:5173", "X-Forwarded-For": "203.0.113.10"},
            )
            tampered_cookie_resp = await client.get(
                "/api/v1/auth/me",
                headers={
                    "Host": "localhost:5173",
                    "Cookie": "omnibrief_session=invalid.token.here",
                },
            )

    assert local_resp.status_code == 200
    assert docker_proxy_resp.status_code == 200
    assert local_resp.json() == {
        "user_id": str(DEFAULT_TEST_OWNER_ID),
        "email": "owner@omnibrief.local",
        "auth_mode": "dev_auto_login",
    }

    for denied in (non_local_host, forwarded_resp, tampered_cookie_resp):
        assert denied.status_code == 401
        assert denied.json()["code"] == "AUTH_REQUIRED"


def test_production_rejects_dev_auto_login_and_defaults_cookie_secure_on_empty_str() -> None:
    with pytest.raises(ValidationError):
        make_test_settings(env="production", dev_auto_login=True)

    prod_settings = make_test_settings(
        env="production",
        dev_auto_login=False,
        session_cookie_secure="",
        owner_password="strong-production-owner-password!",
    )
    assert prod_settings.effective_cookie_secure is True


async def test_owner_login_rate_limits_repeated_failures() -> None:
    app = _auth_app()

    async with app.router.lifespan_context(app):
        async with _build_client(app) as client:
            for _ in range(10):
                failed = await client.post(
                    "/api/v1/auth/login",
                    json={"email": "owner@omnibrief.local", "password": "wrong-password"},
                )
                assert failed.status_code == 401

            throttled = await client.post(
                "/api/v1/auth/login",
                json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
            )

    assert throttled.status_code == 429
    assert throttled.headers["content-type"].startswith("application/problem+json")
    assert throttled.json()["code"] == "RATE_LIMITED"
