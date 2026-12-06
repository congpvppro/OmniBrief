"""HTTP API tests for Phase 1.5 Sources, encrypted scraper credentials, and sync resilience."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.modules.news.domain import canonicalize_url, compute_simhash, compute_url_hash
from app.modules.news.fetchers.common import ScraperReauthRequiredError
from app.modules.news.ports import (
    CurationInput,
    CurationResult,
    FetchedCandidate,
    SourceRecord,
)
from app.modules.news.service import OutboundSourceUrlValidator
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)


class _PublicDnsValidator(OutboundSourceUrlValidator):
    async def validate(self, raw_url: str) -> str:
        from app.infrastructure.http_safety import validate_outbound_url

        async def _resolver(hostname: str) -> list[str]:
            if hostname.startswith("internal-dns."):
                return ["10.0.0.5"]
            return ["93.184.216.34"]

        return await validate_outbound_url(raw_url, host_resolver=_resolver)


class _StaticSourceFetcher:
    def __init__(
        self,
        *,
        candidates_fn: Callable[[SourceRecord, int], Awaitable[list[FetchedCandidate]]],
    ) -> None:
        self._candidates_fn = candidates_fn

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        return await self._candidates_fn(source, max_candidates)


class _Phase15FakeCurator:
    async def curate(self, candidate: CurationInput) -> CurationResult:
        return CurationResult(
            is_ai_related=True,
            importance_score=8,
            tags=("phase15", candidate.source_name.lower().replace(" ", "-")),
            summary=f"Tóm tắt AI cho {candidate.title}.",
            long_summary="- Chi tiết kỹ thuật đã được xác minh.",
        )


async def _login_owner(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_scraper_credentials_require_auth_and_encrypt_without_leaking_secrets() -> None:
    repo = InMemoryNewsRepository()
    app = create_app(
        settings=make_test_settings(news_playwright_enabled=False),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            unauth = await cli.get("/api/v1/news/scraper-credentials")
            assert unauth.status_code == 401
            assert unauth.json()["code"] == "AUTH_REQUIRED"

            await _login_owner(cli)

            initial = await cli.get("/api/v1/news/scraper-credentials")
            assert initial.status_code == 200
            creds = {item["provider"]: item for item in initial.json()["credentials"]}
            assert creds["x"]["status"] == "not_configured"
            assert creds["reddit"]["status"] == "not_configured"

            bad_x = await cli.put(
                "/api/v1/news/scraper-credentials/x",
                json={"auth_token": "only-auth-token"},
            )
            assert bad_x.status_code == 422
            assert bad_x.json()["code"] == "INVALID_SCRAPER_CREDENTIALS"

            secret_auth = "x-secret-auth-token-value-123"
            secret_ct0 = "x-secret-ct0-csrf-token-456"
            saved_x = await cli.put(
                "/api/v1/news/scraper-credentials/x",
                json={"auth_token": secret_auth, "ct0": secret_ct0},
            )
            assert saved_x.status_code == 200
            saved_body = saved_x.json()
            assert saved_body["provider"] == "x"
            assert saved_body["status"] == "connected"
            assert saved_body["cookie_count"] == 2
            assert secret_auth not in saved_x.text
            assert secret_ct0 not in saved_x.text

            stored_row = repo.scraper_credentials[(DEFAULT_TEST_OWNER_ID, "x")]
            assert stored_row.encrypted_payload.startswith("v1:")
            assert secret_auth not in stored_row.encrypted_payload
            assert secret_ct0 not in stored_row.encrypted_payload

            deleted = await cli.delete("/api/v1/news/scraper-credentials/x")
            assert deleted.status_code == 204
            after_delete = await cli.get("/api/v1/news/scraper-credentials")
            after_map = {item["provider"]: item for item in after_delete.json()["credentials"]}
            assert after_map["x"]["status"] == "not_configured"


@pytest.mark.asyncio
async def test_phase15_source_creation_and_sync_resilience_with_reauth_and_filtering() -> None:
    repo = InMemoryNewsRepository()
    yt_source = await repo.create_source(
        data=type(
            "SeedData",
            (),
            {
                "name": "Karpathy YT",
                "source_type": "youtube",
                "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCXUPKJO5MZQN11PqgIvyuvQ",
                "category": "YouTube",
                "is_enabled": True,
                "config_json": {},
            },
        )()
    )
    reddit_source = await repo.create_source(
        data=type(
            "SeedData",
            (),
            {
                "name": "r/MachineLearning",
                "source_type": "reddit",
                "url": "https://www.reddit.com/r/MachineLearning/hot.json",
                "category": "Reddit",
                "is_enabled": True,
                "config_json": {},
            },
        )()
    )
    x_source = await repo.create_source(
        data=type(
            "SeedData",
            (),
            {
                "name": "Andrej Karpathy (X)",
                "source_type": "x_kol",
                "url": "https://x.com/karpathy",
                "category": "X Builders",
                "is_enabled": True,
                "config_json": {},
            },
        )()
    )

    now = datetime.now(UTC)

    async def _fetch_yt(source: SourceRecord, max_candidates: int) -> list[FetchedCandidate]:
        _ = max_candidates
        url = canonicalize_url("https://www.youtube.com/watch?v=yt_phase15")
        return [
            FetchedCandidate(
                source_id=source.id,
                source_type="youtube",
                source_name=source.name,
                canonical_url=url,
                url_hash=compute_url_hash(url),
                title="Building GPT From Scratch",
                raw_content="Full transcript explaining attention matrices.",
                simhash=compute_simhash("Building GPT From Scratch attention"),
                published_at=now - timedelta(minutes=15),
                fetched_at=now,
                metadata_json={"has_transcript": True, "views": 95000, "video_id": "yt_phase15"},
            )
        ]

    async def _fetch_reddit(source: SourceRecord, max_candidates: int) -> list[FetchedCandidate]:
        _ = max_candidates
        url = canonicalize_url("https://www.reddit.com/r/MachineLearning/comments/123/kernel/")
        return [
            FetchedCandidate(
                source_id=source.id,
                source_type="reddit",
                source_name=source.name,
                canonical_url=url,
                url_hash=compute_url_hash(url),
                title="FlashAttention-4 Kernel Notes",
                raw_content="Community discussion on warp specialization.",
                simhash=compute_simhash("FlashAttention-4 Kernel Notes"),
                published_at=now - timedelta(minutes=10),
                fetched_at=now,
                metadata_json={
                    "subreddit": "MachineLearning",
                    "score": 412,
                    "comments": 55,
                    "fetch_mode": "playwright",
                },
            )
        ]

    async def _fetch_x(source: SourceRecord, max_candidates: int) -> list[FetchedCandidate]:
        _ = max_candidates
        cred = await repo.get_scraper_credential(owner_id=DEFAULT_TEST_OWNER_ID, provider="x")
        if cred is None:
            await repo.update_scraper_credential_status(
                owner_id=DEFAULT_TEST_OWNER_ID,
                provider="x",
                status="reauth_required",
                status_detail="Missing X session cookies.",
            )
            raise ScraperReauthRequiredError(provider="x", reason="Missing X session cookies.")
        url = canonicalize_url("https://x.com/karpathy/status/9001")
        return [
            FetchedCandidate(
                source_id=source.id,
                source_type="x_kol",
                source_name=source.name,
                canonical_url=url,
                url_hash=compute_url_hash(url),
                title="@karpathy: Minimalist LLM training recipes",
                raw_content="Minimalist LLM training recipes published today.",
                simhash=compute_simhash("Minimalist LLM training recipes"),
                published_at=now - timedelta(minutes=5),
                fetched_at=now,
                metadata_json={"handle": "karpathy", "likes": 4200, "reposts": 610},
            )
        ]

    async with httpx.AsyncClient() as probe_cli:
        validator = _PublicDnsValidator(http_client=probe_cli)
        app = create_app(
            settings=make_test_settings(news_playwright_enabled=False),
            llm_settings=make_test_llm_settings(),
            embedding_settings=make_test_embedding_settings(api_key=None),
            db_health=FakeDatabaseHealthChecker(),
            news_repository=repo,
            news_fetchers={
                "youtube": _StaticSourceFetcher(candidates_fn=_fetch_yt),
                "reddit": _StaticSourceFetcher(candidates_fn=_fetch_reddit),
                "x_kol": _StaticSourceFetcher(candidates_fn=_fetch_x),
            },
            news_curator=_Phase15FakeCurator(),
            source_url_validator=validator,
        )

        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://localhost"
            ) as cli:
                await _login_owner(cli)

                # Creating custom YouTube/Reddit/X sources normalizes URLs & blocks unsafe ones
                yt_created = await cli.post(
                    "/api/v1/news/sources",
                    json={
                        "name": "Two Minute Papers",
                        "source_type": "youtube",
                        "url": "https://www.youtube.com/channel/UCbfYPyITQ-7l4upoX8nvctg",
                        "category": "YouTube",
                        "is_enabled": False,
                    },
                )
                assert yt_created.status_code == 201
                assert (
                    yt_created.json()["url"]
                    == "https://www.youtube.com/feeds/videos.xml?channel_id=UCbfYPyITQ-7l4upoX8nvctg"
                )

                reddit_created = await cli.post(
                    "/api/v1/news/sources",
                    json={
                        "name": "r/LocalLLaMA",
                        "source_type": "reddit",
                        "url": "r/LocalLLaMA",
                        "category": "Reddit",
                        "is_enabled": False,
                    },
                )
                assert reddit_created.status_code == 201
                assert (
                    reddit_created.json()["url"] == "https://www.reddit.com/r/LocalLLaMA/hot.json"
                )

                x_created = await cli.post(
                    "/api/v1/news/sources",
                    json={
                        "name": "OpenAI X",
                        "source_type": "x_kol",
                        "url": "@OpenAI",
                        "category": "X Builders",
                        "is_enabled": False,
                    },
                )
                assert x_created.status_code == 201
                assert x_created.json()["url"] == "https://x.com/OpenAI"

                bad_x_url = await cli.post(
                    "/api/v1/news/sources",
                    json={
                        "name": "Bad SSRF X",
                        "source_type": "x_kol",
                        "url": "http://127.0.0.1:8080/karpathy",
                    },
                )
                assert bad_x_url.status_code == 422

                # Sync 1: X fails with reauth error; YouTube + Reddit still succeed cleanly
                sync_1 = await cli.post("/api/v1/news/sync")
                assert sync_1.status_code == 200
                run_1 = sync_1.json()["run"]
                assert run_1["status"] == "completed"
                assert run_1["curated_count"] == 2
                assert run_1["failed_count"] == 1

                # Save encrypted X cookies, then Sync 2 curates X KOL article
                save_x = await cli.put(
                    "/api/v1/news/scraper-credentials/x",
                    json={"auth_token": "valid-auth", "ct0": "valid-ct0"},
                )
                assert save_x.status_code == 200

                sync_2 = await cli.post("/api/v1/news/sync")
                assert sync_2.status_code == 200
                assert sync_2.json()["run"]["curated_count"] == 1
                assert sync_2.json()["run"]["failed_count"] == 0

                # Filter Daily Brief by source_type for youtube, reddit, and x_kol
                _ = (yt_source, reddit_source, x_source)
                for src_type, expected_title in (
                    ("youtube", "Building GPT From Scratch"),
                    ("reddit", "FlashAttention-4 Kernel Notes"),
                    ("x_kol", "@karpathy: Minimalist LLM training recipes"),
                ):
                    brief = await cli.get(f"/api/v1/news/brief?source_type={src_type}")
                    assert brief.status_code == 200
                    titles = [art["title"] for art in brief.json()["articles"]]
                    assert titles == [expected_title]


@pytest.mark.asyncio
async def test_interactive_x_login_endpoint_lifecycle() -> None:
    class _SuccessXLogin:
        async def capture(self, *, timeout_seconds: float = 180.0) -> list[dict[str, object]]:
            _ = timeout_seconds
            return [
                {"name": "auth_token", "value": "browser-auth-secret", "domain": ".x.com"},
                {"name": "ct0", "value": "browser-ct0-secret", "domain": ".x.com"},
            ]

    class _TimeoutXLogin:
        async def capture(self, *, timeout_seconds: float = 180.0) -> list[dict[str, object]]:
            _ = timeout_seconds
            raise TimeoutError("Timed out after 10s waiting for X login.")

    repo = InMemoryNewsRepository()
    app = create_app(
        settings=make_test_settings(env="development", news_playwright_enabled=True),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        interactive_x_login=_SuccessXLogin(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            unauth = await cli.post("/api/v1/news/scraper-credentials/x/interactive-login")
            assert unauth.status_code == 401

            await _login_owner(cli)
            ok = await cli.post(
                "/api/v1/news/scraper-credentials/x/interactive-login",
                json={"timeout_seconds": 30},
            )
            assert ok.status_code == 200
            assert ok.json()["status"] == "connected"
            assert ok.json()["cookie_count"] == 2
            assert "browser-auth-secret" not in ok.text
            assert "browser-ct0-secret" not in ok.text

            stored = repo.scraper_credentials[(DEFAULT_TEST_OWNER_ID, "x")]
            assert stored.encrypted_payload.startswith("v1:")
            assert "browser-auth-secret" not in stored.encrypted_payload

    # Unavailable when Playwright disabled in settings
    repo_disabled = InMemoryNewsRepository()
    app_disabled = create_app(
        settings=make_test_settings(env="development", news_playwright_enabled=False),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo_disabled,
    )
    async with app_disabled.router.lifespan_context(app_disabled):
        async with AsyncClient(
            transport=ASGITransport(app=app_disabled), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            resp = await cli.post("/api/v1/news/scraper-credentials/x/interactive-login")
            assert resp.status_code == 409
            assert resp.json()["code"] == "INTERACTIVE_LOGIN_UNAVAILABLE"

    # Timed out / closed browser -> 409 INTERACTIVE_LOGIN_FAILED
    app_timeout = create_app(
        settings=make_test_settings(env="development", news_playwright_enabled=True),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        interactive_x_login=_TimeoutXLogin(),
    )
    async with app_timeout.router.lifespan_context(app_timeout):
        async with AsyncClient(
            transport=ASGITransport(app=app_timeout), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            resp = await cli.post("/api/v1/news/scraper-credentials/x/interactive-login")
            assert resp.status_code == 409
            assert resp.json()["code"] == "INTERACTIVE_LOGIN_FAILED"


@pytest.mark.asyncio
async def test_interactive_x_login_returns_unavailable_on_isolated_desktop() -> None:
    from app.infrastructure.browser.x_interactive_login import (
        InteractiveDisplayUnavailableError,
    )

    detail_msg = (
        "The backend server is running in a background/isolated desktop session "
        "and cannot open a visible browser window."
    )

    class _UnavailableDesktopLogin:
        async def capture(self, *, timeout_seconds: float = 180.0) -> list[dict[str, object]]:
            _ = timeout_seconds
            raise InteractiveDisplayUnavailableError(detail_msg)

    app = create_app(
        settings=make_test_settings(env="development", news_playwright_enabled=True),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        interactive_x_login=_UnavailableDesktopLogin(),
    )
    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            resp = await cli.post("/api/v1/news/scraper-credentials/x/interactive-login")
            assert resp.status_code == 409
            body = resp.json()
            assert body["code"] == "INTERACTIVE_LOGIN_UNAVAILABLE"
            assert body["detail"] == detail_msg
