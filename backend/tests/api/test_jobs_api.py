"""HTTP API contract tests for `/api/v1/jobs/*` endpoints and RFC 9457 auth enforcement."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient

from app.infrastructure.http_safety import UnsafeOutboundUrlError
from app.main import create_app
from app.modules.jobs.ports import RawJobCandidate
from tests.conftest import (
    FakeDatabaseHealthChecker,
    FakeJobSourceAdapter,
    InMemoryEmailRepository,
    InMemoryJobRepository,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_gmail_oauth_settings,
    make_test_llm_settings,
    make_test_settings,
)


async def _login_owner(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200


async def _fake_url_validator(url: str) -> str:
    if "127.0.0.1" in url or "localhost" in url:
        raise UnsafeOutboundUrlError("Localhost/private URL blocked.")
    return url


@pytest.mark.asyncio
async def test_jobs_endpoints_require_verified_actor_401() -> None:
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        job_repository=InMemoryJobRepository(),
        job_adapters={},
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            for method, path in (
                ("GET", "/api/v1/jobs/boards"),
                ("GET", "/api/v1/jobs/watches"),
                ("POST", "/api/v1/jobs/watches"),
                ("POST", "/api/v1/jobs/watches/onboarding"),
                ("POST", "/api/v1/jobs/sync"),
                ("GET", "/api/v1/jobs/sync/latest"),
                ("GET", "/api/v1/jobs/postings"),
            ):
                resp = await cli.request(method, path)
                assert resp.status_code == 401
                assert resp.headers["content-type"].startswith("application/problem+json")
                assert resp.json()["code"] == "AUTH_REQUIRED"


@pytest.mark.asyncio
async def test_jobs_boards_onboarding_sync_and_postings_api_flow() -> None:
    now = datetime.now(UTC)
    job_repo = InMemoryJobRepository()
    linkedin_adapter = FakeJobSourceAdapter(
        board_name="linkedin",
        candidates=[
            RawJobCandidate(
                board="linkedin",
                external_id="li-api-1",
                apply_url="https://vn.linkedin.com/jobs/view/api-ai-1",
                title="Senior AI Engineer",
                company="FPT Software",
                location_raw="TP.HCM",
                country="Vietnam",
                description_raw="<p>Hybrid role building LLM agents with Python & FastAPI.</p>",
                posted_at=now,
                salary_raw="35 - 55 triệu",
                source_tags=("Python", "LLM"),
            ),
        ],
    )
    indeed_adapter = FakeJobSourceAdapter(
        board_name="indeed",
        candidates=[
            RawJobCandidate(
                board="indeed",
                external_id="in-api-1",
                apply_url="https://vn.indeed.com/viewjob?jk=api-in-1",
                title="Remote Staff Backend Engineer",
                company="Global Tech",
                location_raw="Remote",
                country="USA",
                description_raw="<p>Distributed Go and PostgreSQL services.</p>",
                posted_at=now,
                salary_min_amount=160000,
                salary_max_amount=190000,
                salary_currency="USD",
                salary_interval="yearly",
                is_remote=True,
                source_tags=("Go", "PostgreSQL"),
            ),
        ],
    )

    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        job_repository=job_repo,
        job_adapters={"linkedin": linkedin_adapter, "indeed": indeed_adapter},
        job_url_validator=_fake_url_validator,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            boards_resp = await cli.get("/api/v1/jobs/boards")
            assert boards_resp.status_code == 200
            boards_data = boards_resp.json()
            assert any(b["id"] == "linkedin" for b in boards_data["boards"])
            assert len(boards_data["role_presets"]) >= 5
            assert len(boards_data["ats_presets"]) >= 3

            # Reject SSRF ATS URL on watch creation.
            bad_watch_resp = await cli.post(
                "/api/v1/jobs/watches",
                json={
                    "name": "Bad SSRF",
                    "keywords": ["AI Engineer"],
                    "ats_urls": ["http://127.0.0.1:8080/internal"],
                },
            )
            assert bad_watch_resp.status_code == 400
            assert bad_watch_resp.json()["code"] == "JOB_WATCH_URL_UNSAFE"

            # 1-click onboarding creates watch and scans boards.
            onboard_resp = await cli.post(
                "/api/v1/jobs/watches/onboarding",
                json={
                    "roles": ["ai_ml", "backend"],
                    "work_modes": ["remote", "hybrid"],
                    "cities": ["Ho Chi Minh City"],
                    "include_starter_ats": True,
                    "background": False,
                },
            )
            assert onboard_resp.status_code == 200
            onboard_json = onboard_resp.json()
            assert len(onboard_json["watches"]) == 1
            assert onboard_json["sync"]["run"]["status"] == "completed"
            assert onboard_json["sync"]["run"]["inserted_count"] == 2

            watches_resp = await cli.get("/api/v1/jobs/watches")
            assert watches_resp.status_code == 200
            assert len(watches_resp.json()["watches"]) == 1

            latest_resp = await cli.get("/api/v1/jobs/sync/latest")
            assert latest_resp.status_code == 200
            assert latest_resp.json()["run"]["id"] == onboard_json["sync"]["run"]["id"]

            # List postings and filter by work_mode.
            postings_resp = await cli.get("/api/v1/jobs/postings")
            assert postings_resp.status_code == 200
            postings_json = postings_resp.json()
            assert postings_json["total"] == 2

            remote_resp = await cli.get("/api/v1/jobs/postings?work_mode=remote")
            assert remote_resp.status_code == 200
            assert remote_resp.json()["total"] == 1
            assert remote_resp.json()["postings"][0]["salary_currency"] == "USD"

            # Manual sync endpoint.
            manual_sync = await cli.post("/api/v1/jobs/sync", json={"background": False})
            assert manual_sync.status_code == 200
            assert manual_sync.json()["run"]["status"] == "completed"
            assert manual_sync.json()["run"]["updated_count"] == 2

            # Update posting status -> saved.
            posting_id = postings_json["postings"][0]["id"]
            patch_resp = await cli.patch(
                f"/api/v1/jobs/postings/{posting_id}/status",
                json={"status": "saved"},
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["status"] == "saved"
