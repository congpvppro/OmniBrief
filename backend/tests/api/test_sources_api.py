"""HTTP API tests for Source Management CRUD, SSRF rejection, duplicates, and auth."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.infrastructure.http_safety import (
    UnsafeOutboundUrlError,
    safe_http_get,
    validate_outbound_url,
)
from app.main import create_app
from app.modules.news.domain import (
    DEFAULT_AI_RSS_SOURCES,
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
)
from app.modules.news.ports import CurationInput, CurationResult, FetchedCandidate, SourceRecord
from tests.conftest import (
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)


class _RecordingUrlValidator:
    """Deterministic validator using real `validate_outbound_url` + `safe_http_get`."""

    def __init__(self, http_client: httpx.AsyncClient) -> None:
        self._http_client = http_client

    async def validate(self, raw_url: str) -> str:
        async def _resolver(hostname: str) -> list[str]:
            if hostname.startswith("internal-dns."):
                return ["10.0.0.5"]
            return ["93.184.216.34"]

        checked = await validate_outbound_url(raw_url, host_resolver=_resolver)
        try:
            await safe_http_get(
                self._http_client,
                checked,
                timeout_seconds=5.0,
                headers={"User-Agent": "OmniBrief-Test"},
                host_resolver=_resolver,
            )
        except httpx.HTTPError:
            pass
        return checked


class _PerSourceFetcher:
    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        if "custom-ai.example.com" not in source.url:
            return []
        canonical = canonicalize_url("https://custom-ai.example.com/posts/new-model")
        body = "Custom RSS source article body covering efficient transformer inference."
        now = datetime.now(UTC)
        return [
            FetchedCandidate(
                source_id=source.id,
                source_type=source.source_type,
                source_name=source.name,
                canonical_url=canonical,
                url_hash=compute_url_hash(canonical),
                title="Custom RSS Inference Release",
                raw_content=body,
                simhash=compute_simhash(body),
                published_at=now,
                fetched_at=now,
            )
        ][:max_candidates]


class _FakeCurator:
    async def curate(self, candidate: CurationInput) -> CurationResult:
        return CurationResult(
            is_ai_related=True,
            importance_score=8,
            tags=("custom", "inference"),
            summary=f"Tóm tắt cho {candidate.title}.",
            long_summary=None,
        )


def _mock_transport_handler(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if url == "https://redirect-ssrf.example.com/feed.xml":
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
    if url == "https://redirect-loopback.example.com/feed.xml":
        return httpx.Response(301, headers={"Location": "http://127.0.0.1:8080/admin"})
    return httpx.Response(200, text="<rss/>")


async def _login_owner(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_sources_routes_require_owner_auth() -> None:
    repo = InMemoryNewsRepository()
    transport = httpx.MockTransport(_mock_transport_handler)
    async with httpx.AsyncClient(transport=transport) as http_cli:
        app = create_app(
            settings=make_test_settings(),
            llm_settings=make_test_llm_settings(),
            embedding_settings=make_test_embedding_settings(),
            db_health=FakeDatabaseHealthChecker(),
            news_repository=repo,
            news_fetchers={"rss": _PerSourceFetcher()},
            news_curator=_FakeCurator(),
            source_url_validator=_RecordingUrlValidator(http_cli),
        )

        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://localhost"
            ) as cli:
                for method, path, payload in (
                    ("GET", "/api/v1/news/sources", None),
                    (
                        "POST",
                        "/api/v1/news/sources",
                        {"name": "Custom", "url": "https://custom-ai.example.com/feed.xml"},
                    ),
                    ("PATCH", f"/api/v1/news/sources/{uuid4()}", {"is_enabled": False}),
                    ("DELETE", f"/api/v1/news/sources/{uuid4()}", None),
                ):
                    resp = await cli.request(method, path, json=payload)
                    assert resp.status_code == 401
                    assert resp.headers["content-type"].startswith("application/problem+json")
                    assert resp.json()["code"] == "AUTH_REQUIRED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unsafe_url",
    [
        "http://127.0.0.1:8080/feed.xml",
        "http://localhost/feed.xml",
        "http://[::1]/feed.xml",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/feed.xml",
        "http://192.168.1.50/feed.xml",
        "http://172.16.0.1/feed.xml",
        "http://internal-dns.example.com/feed.xml",
        "ftp://example.com/feed.xml",
        "file:///etc/passwd",
        "https://redirect-ssrf.example.com/feed.xml",
        "https://redirect-loopback.example.com/feed.xml",
    ],
)
async def test_create_and_update_source_reject_ssrf_urls_with_422(unsafe_url: str) -> None:
    repo = InMemoryNewsRepository()
    transport = httpx.MockTransport(_mock_transport_handler)
    async with httpx.AsyncClient(transport=transport) as http_cli:
        app = create_app(
            settings=make_test_settings(),
            llm_settings=make_test_llm_settings(),
            embedding_settings=make_test_embedding_settings(),
            db_health=FakeDatabaseHealthChecker(),
            news_repository=repo,
            news_fetchers={"rss": _PerSourceFetcher()},
            news_curator=_FakeCurator(),
            source_url_validator=_RecordingUrlValidator(http_cli),
        )

        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://localhost"
            ) as cli:
                await _login_owner(cli)

                create_resp = await cli.post(
                    "/api/v1/news/sources",
                    json={"name": "Bad Source", "url": unsafe_url, "category": "Custom RSS"},
                )
                assert create_resp.status_code == 422
                assert create_resp.headers["content-type"].startswith("application/problem+json")
                assert create_resp.json()["code"] == "UNSAFE_SOURCE_URL"
                assert len(repo.sources) == 0

                valid_resp = await cli.post(
                    "/api/v1/news/sources",
                    json={
                        "name": "Safe Source",
                        "url": "https://custom-ai.example.com/feed.xml",
                        "category": "Custom RSS",
                    },
                )
                assert valid_resp.status_code == 201
                source_id = valid_resp.json()["id"]

                patch_resp = await cli.patch(
                    f"/api/v1/news/sources/{source_id}",
                    json={"url": unsafe_url},
                )
                assert patch_resp.status_code == 422
                assert patch_resp.json()["code"] == "UNSAFE_SOURCE_URL"
                assert repo.sources[UUID(source_id)].url == "https://custom-ai.example.com/feed.xml"


@pytest.mark.asyncio
async def test_source_crud_duplicate_url_409_and_sync_effect() -> None:
    repo = InMemoryNewsRepository()
    await repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES[:2])

    transport = httpx.MockTransport(_mock_transport_handler)
    async with httpx.AsyncClient(transport=transport) as http_cli:
        app = create_app(
            settings=make_test_settings(),
            llm_settings=make_test_llm_settings(),
            embedding_settings=make_test_embedding_settings(),
            db_health=FakeDatabaseHealthChecker(),
            news_repository=repo,
            news_fetchers={"rss": _PerSourceFetcher()},
            news_curator=_FakeCurator(),
            source_url_validator=_RecordingUrlValidator(http_cli),
        )

        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://localhost"
            ) as cli:
                await _login_owner(cli)

                list_resp = await cli.get("/api/v1/news/sources")
                assert list_resp.status_code == 200
                list_data = list_resp.json()
                assert list_data["total"] == 2
                assert all(item["is_custom"] is False for item in list_data["sources"])

                # Create custom RSS source with tracking params that get canonicalized
                create_resp = await cli.post(
                    "/api/v1/news/sources",
                    json={
                        "name": "Custom AI Lab",
                        "url": "https://custom-ai.example.com/feed.xml/?utm_source=web",
                        "category": "Custom RSS",
                    },
                )
                assert create_resp.status_code == 201
                created = create_resp.json()
                assert created["name"] == "Custom AI Lab"
                assert created["url"] == "https://custom-ai.example.com/feed.xml"
                assert created["is_custom"] is True
                assert created["is_enabled"] is True

                # Duplicate canonical URL returns 409
                dup_resp = await cli.post(
                    "/api/v1/news/sources",
                    json={
                        "name": "Duplicate Feed",
                        "url": "https://custom-ai.example.com/feed.xml",
                    },
                )
                assert dup_resp.status_code == 409
                assert dup_resp.headers["content-type"].startswith("application/problem+json")
                assert dup_resp.json()["code"] == "DUPLICATE_SOURCE_URL"

                # Enabled custom source participates in sync
                sync_enabled = await cli.post("/api/v1/news/sync")
                assert sync_enabled.status_code == 200
                assert sync_enabled.json()["run"]["curated_count"] == 1

                # Disable custom source via PATCH and verify next sync does not fetch it
                source_id = created["id"]
                patch_resp = await cli.patch(
                    f"/api/v1/news/sources/{source_id}",
                    json={"is_enabled": False, "name": "Custom AI Lab Paused"},
                )
                assert patch_resp.status_code == 200
                assert patch_resp.json()["is_enabled"] is False
                assert patch_resp.json()["name"] == "Custom AI Lab Paused"

                sync_disabled = await cli.post("/api/v1/news/sync")
                assert sync_disabled.status_code == 200
                assert sync_disabled.json()["run"]["fetched_count"] == 0

                # Delete custom source
                del_resp = await cli.delete(f"/api/v1/news/sources/{source_id}")
                assert del_resp.status_code == 204

                # Second delete returns 404
                del_missing = await cli.delete(f"/api/v1/news/sources/{source_id}")
                assert del_missing.status_code == 404
                assert del_missing.json()["code"] == "SOURCE_NOT_FOUND"

                # PATCH missing source returns 404
                patch_missing = await cli.patch(
                    f"/api/v1/news/sources/{uuid4()}",
                    json={"is_enabled": True},
                )
                assert patch_missing.status_code == 404
                assert patch_missing.json()["code"] == "SOURCE_NOT_FOUND"

    assert UnsafeOutboundUrlError is not None
