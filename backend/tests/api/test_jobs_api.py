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
                ("PATCH", "/api/v1/jobs/watches/00000000-0000-0000-0000-000000000001"),
                ("DELETE", "/api/v1/jobs/watches/00000000-0000-0000-0000-000000000001"),
                ("POST", "/api/v1/jobs/watches/onboarding"),
                ("POST", "/api/v1/jobs/sync"),
                ("GET", "/api/v1/jobs/sync/latest"),
                ("GET", "/api/v1/jobs/postings"),
                ("GET", "/api/v1/jobs/postings/facets"),
                ("GET", "/api/v1/jobs/postings/00000000-0000-0000-0000-000000000001"),
                ("PATCH", "/api/v1/jobs/postings/00000000-0000-0000-0000-000000000001/status"),
                ("DELETE", "/api/v1/jobs/postings/00000000-0000-0000-0000-000000000001"),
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


@pytest.mark.asyncio
async def test_jobs_postings_facets_and_multi_criteria_filtering_api() -> None:
    now = datetime.now(UTC)
    job_repo = InMemoryJobRepository()
    linkedin_adapter = FakeJobSourceAdapter(
        board_name="linkedin",
        candidates=[
            RawJobCandidate(
                board="linkedin",
                external_id="li-f1",
                apply_url="https://vn.linkedin.com/jobs/view/facets-1",
                title="Senior AI Engineer",
                company="VNG Cloud",
                location_raw="TP.HCM",
                country="Vietnam",
                description_raw="<p>Build LLM RAG pipelines with Python and PyTorch.</p>",
                posted_at=now,
                salary_raw="40 - 60 triệu",
                source_tags=("PyTorch", "RAG"),
            ),
            RawJobCandidate(
                board="linkedin",
                external_id="li-f2",
                apply_url="https://vn.linkedin.com/jobs/view/facets-2",
                title="Junior Frontend Engineer",
                company="Shopee",
                location_raw="TP.HCM",
                country="Vietnam",
                description_raw="<p>Onsite React and TypeScript UI team.</p>",
                posted_at=now,
                native_work_mode="onsite",
                source_tags=("React", "TypeScript"),
            ),
        ],
    )
    indeed_adapter = FakeJobSourceAdapter(
        board_name="indeed",
        candidates=[
            RawJobCandidate(
                board="indeed",
                external_id="in-f1",
                apply_url="https://vn.indeed.com/viewjob?jk=facets-3",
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
            create_resp = await cli.post(
                "/api/v1/jobs/watches",
                json={
                    "name": "All Roles",
                    "keywords": ["Engineer"],
                    "enabled_boards": ["linkedin", "indeed"],
                },
            )
            assert create_resp.status_code == 200
            sync_resp = await cli.post("/api/v1/jobs/sync", json={"background": False})
            assert sync_resp.status_code == 200

            # Route ordering: /postings/facets must not be treated as {posting_id} UUID.
            facets_resp = await cli.get("/api/v1/jobs/postings/facets")
            assert facets_resp.status_code == 200
            facets = facets_resp.json()
            assert {item["value"]: item["count"] for item in facets["boards"]} == {
                "linkedin": 2,
                "indeed": 1,
            }
            assert {item["value"]: item["count"] for item in facets["role_categories"]}[
                "ai_ml"
            ] == 1
            assert {item["value"]: item["count"] for item in facets["work_modes"]}["remote"] == 1
            assert any(item["value"] == "PyTorch" for item in facets["top_skills"])

            # Filter by board + role_category + salary_disclosed + skill + query + pagination.
            filtered = await cli.get(
                "/api/v1/jobs/postings",
                params={
                    "board": "linkedin",
                    "role_category": "ai_ml",
                    "salary_disclosed": "true",
                    "skill": "PyTorch",
                    "query": "RAG",
                },
            )
            assert filtered.status_code == 200
            filtered_body = filtered.json()
            assert filtered_body["total"] == 1
            ai_posting_id = filtered_body["postings"][0]["id"]

            # Detail retrieval + status transition -> facets respect status filter.
            detail_resp = await cli.get(f"/api/v1/jobs/postings/{ai_posting_id}")
            assert detail_resp.status_code == 200
            assert detail_resp.json()["title"] == "Senior AI Engineer"

            status_resp = await cli.patch(
                f"/api/v1/jobs/postings/{ai_posting_id}/status",
                json={"status": "saved"},
            )
            assert status_resp.status_code == 200

            saved_facets = await cli.get("/api/v1/jobs/postings/facets?status=saved")
            assert saved_facets.status_code == 200
            assert saved_facets.json()["role_categories"] == [{"value": "ai_ml", "count": 1}]

            # Sort salary_desc and paginate offset/limit.
            paged = await cli.get(
                "/api/v1/jobs/postings",
                params={"sort": "salary_desc", "limit": 1, "offset": 1},
            )
            assert paged.status_code == 200
            assert paged.json()["total"] == 3
            assert len(paged.json()["postings"]) == 1
            assert paged.json()["offset"] == 1
            assert paged.json()["limit"] == 1


@pytest.mark.asyncio
async def test_jobs_watch_patch_delete_and_ssrf_api() -> None:
    job_repo = InMemoryJobRepository()
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        job_repository=job_repo,
        job_adapters={},
        job_url_validator=_fake_url_validator,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            create_resp = await cli.post(
                "/api/v1/jobs/watches",
                json={
                    "name": "AI & Backend",
                    "keywords": ["AI Engineer"],
                    "location": "Ho Chi Minh City",
                    "country": "Vietnam",
                    "include_remote": True,
                    "enabled_boards": ["linkedin", "indeed"],
                    "ats_urls": ["https://boards.greenhouse.io/anthropic"],
                },
            )
            assert create_resp.status_code == 200
            watch_id = create_resp.json()["id"]

            # Reject SSRF URL on PATCH.
            ssrf_patch = await cli.patch(
                f"/api/v1/jobs/watches/{watch_id}",
                json={"ats_urls": ["http://127.0.0.1:8000/internal"]},
            )
            assert ssrf_patch.status_code == 400
            assert ssrf_patch.json()["code"] == "JOB_WATCH_URL_UNSAFE"

            # Valid PATCH updates fields and toggles is_enabled.
            ok_patch = await cli.patch(
                f"/api/v1/jobs/watches/{watch_id}",
                json={
                    "name": "Updated AI Watch",
                    "keywords": ["AI Engineer", "LLM Engineer"],
                    "location": None,
                    "include_remote": False,
                    "is_enabled": False,
                },
            )
            assert ok_patch.status_code == 200
            patched_body = ok_patch.json()
            assert patched_body["name"] == "Updated AI Watch"
            assert patched_body["keywords"] == ["AI Engineer", "LLM Engineer"]
            assert patched_body["location"] is None
            assert patched_body["include_remote"] is False
            assert patched_body["is_enabled"] is False

            # Delete watch -> 204, then 404 on subsequent delete/patch.
            del_resp = await cli.delete(f"/api/v1/jobs/watches/{watch_id}")
            assert del_resp.status_code == 204

            missing_patch = await cli.patch(
                f"/api/v1/jobs/watches/{watch_id}",
                json={"is_enabled": True},
            )
            assert missing_patch.status_code == 404
            assert missing_patch.json()["code"] == "JOB_WATCH_NOT_FOUND"

            missing_del = await cli.delete(f"/api/v1/jobs/watches/{watch_id}")
            assert missing_del.status_code == 404
            assert missing_del.json()["code"] == "JOB_WATCH_NOT_FOUND"


@pytest.mark.asyncio
async def test_jobs_delete_posting_and_expired_filter_api() -> None:
    from datetime import timedelta
    from uuid import uuid4

    from app.modules.jobs.ports import JobPostingRecord

    now = datetime.now(UTC)
    job_repo = InMemoryJobRepository()
    other_owner_id = uuid4()
    other_posting_id = uuid4()
    job_repo.postings[other_posting_id] = JobPostingRecord(
        id=other_posting_id,
        owner_id=other_owner_id,
        primary_board="linkedin",
        external_id="other-1",
        apply_url="https://vn.linkedin.com/jobs/view/other-1",
        canonical_url_hash="other-hash",
        dedup_fingerprint="other-fp",
        title="Other Owner Role",
        company="Other Corp",
        company_normalized="other",
        location_raw="Remote",
        country="Vietnam",
        city=None,
        role_category="backend",
        work_mode="remote",
        seniority="senior",
        employment_type="full_time",
        salary_min=None,
        salary_max=None,
        salary_currency=None,
        salary_interval=None,
        salary_raw=None,
        source_tags=(),
        labels=(),
        skills=(),
        description_clean="Other owner posting",
        seen_sources=(),
        raw_metadata_json={},
        status="saved",
        is_expired=True,
        expires_at=now - timedelta(days=1),
        posted_at=now - timedelta(days=3),
        first_seen_at=now - timedelta(days=3),
        last_seen_at=now - timedelta(days=3),
        created_at=now - timedelta(days=3),
        updated_at=now - timedelta(days=1),
    )

    linkedin_adapter = FakeJobSourceAdapter(
        board_name="linkedin",
        candidates=[
            RawJobCandidate(
                board="linkedin",
                external_id="li-del-1",
                apply_url="https://vn.linkedin.com/jobs/view/del-1",
                title="Saved Expired Engineer",
                company="VNG",
                location_raw="TP.HCM",
                country="Vietnam",
                description_raw="<p>Keep saved history even when expired.</p>",
                posted_at=now - timedelta(days=2),
                expires_at=now + timedelta(days=2),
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
        job_adapters={"linkedin": linkedin_adapter},
        job_url_validator=_fake_url_validator,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            await cli.post(
                "/api/v1/jobs/watches",
                json={
                    "name": "Watch",
                    "keywords": ["Engineer"],
                    "enabled_boards": ["linkedin"],
                },
            )
            await cli.post("/api/v1/jobs/sync", json={"background": False})
            listed = (await cli.get("/api/v1/jobs/postings")).json()
            posting_id = listed["postings"][0]["id"]

            # Save posting, expire its deadline, and sync again -> protected with is_expired=true.
            await cli.patch(
                f"/api/v1/jobs/postings/{posting_id}/status",
                json={"status": "saved"},
            )
            from dataclasses import replace
            from uuid import UUID

            pid = UUID(posting_id)
            job_repo.postings[pid] = replace(
                job_repo.postings[pid],
                expires_at=now - timedelta(hours=2),
            )
            linkedin_adapter.candidates = []
            sync2 = await cli.post("/api/v1/jobs/sync", json={"background": False})
            assert sync2.status_code == 200
            assert sync2.json()["run"]["pruned_count"] == 1

            # Hidden by default when include_expired=false, visible when include_expired=true.
            active_resp = await cli.get("/api/v1/jobs/postings")
            assert active_resp.json()["total"] == 0
            expired_resp = await cli.get(
                "/api/v1/jobs/postings",
                params={"status": "saved", "include_expired": "true"},
            )
            assert expired_resp.status_code == 200
            assert expired_resp.json()["total"] == 1
            assert expired_resp.json()["postings"][0]["is_expired"] is True

            # Cannot delete another owner's posting -> 404.
            cross_del = await cli.delete(f"/api/v1/jobs/postings/{other_posting_id}")
            assert cross_del.status_code == 404
            assert cross_del.json()["code"] == "JOB_POSTING_NOT_FOUND"
            assert other_posting_id in job_repo.postings

            # Delete owner's posting -> 204, then 404 on subsequent GET/DELETE.
            del_resp = await cli.delete(f"/api/v1/jobs/postings/{posting_id}")
            assert del_resp.status_code == 204

            get_after = await cli.get(f"/api/v1/jobs/postings/{posting_id}")
            assert get_after.status_code == 404
            assert get_after.json()["code"] == "JOB_POSTING_NOT_FOUND"

            del_again = await cli.delete(f"/api/v1/jobs/postings/{posting_id}")
            assert del_again.status_code == 404
            assert del_again.json()["code"] == "JOB_POSTING_NOT_FOUND"


@pytest.mark.asyncio
async def test_jobs_watch_rejects_oversized_and_unknown_enabled_boards_api() -> None:
    job_repo = InMemoryJobRepository()
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        job_repository=job_repo,
        job_adapters={},
        job_url_validator=_fake_url_validator,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            oversized_resp = await cli.post(
                "/api/v1/jobs/watches",
                json={
                    "name": "Too Many Boards",
                    "keywords": ["AI Engineer"],
                    "enabled_boards": ["linkedin"] * 21,
                },
            )
            assert oversized_resp.status_code == 422

            unknown_resp = await cli.post(
                "/api/v1/jobs/watches",
                json={
                    "name": "Unknown Board",
                    "keywords": ["AI Engineer"],
                    "enabled_boards": ["linkedin", "not_a_real_board"],
                },
            )
            assert unknown_resp.status_code == 400
            assert unknown_resp.json()["code"] == "JOB_WATCH_CONFIG_INVALID"

            valid_resp = await cli.post(
                "/api/v1/jobs/watches",
                json={
                    "name": "Valid Board Watch",
                    "keywords": ["AI Engineer"],
                    "enabled_boards": ["linkedin"],
                },
            )
            assert valid_resp.status_code == 200
            watch_id = valid_resp.json()["id"]

            oversized_patch = await cli.patch(
                f"/api/v1/jobs/watches/{watch_id}",
                json={"enabled_boards": ["linkedin"] * 21},
            )
            assert oversized_patch.status_code == 422

            unknown_patch = await cli.patch(
                f"/api/v1/jobs/watches/{watch_id}",
                json={"enabled_boards": ["fake_board"]},
            )
            assert unknown_patch.status_code == 400
            assert unknown_patch.json()["code"] == "JOB_WATCH_CONFIG_INVALID"
