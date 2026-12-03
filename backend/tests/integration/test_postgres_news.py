"""Real PostgreSQL 16 + pgvector integration tests for News schema, seeding, and API."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app.core.actor import ActorContext
from app.core.config import LlmSettings
from app.infrastructure.llm.client import OpenAICompatibleLlmClient
from app.main import create_app
from app.modules.news.curation import NewsCurationWorkflow
from app.modules.news.domain import DEFAULT_AI_RSS_SOURCES
from app.modules.news.fetchers.rss import RssSourceFetcher
from app.modules.news.ports import FetchedCandidate, SourceRecord
from app.modules.news.public import NewsPublicFacade
from app.modules.news.service import OutboundSourceUrlValidator
from tests.conftest import DEFAULT_TEST_OWNER_ID, make_test_settings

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
async def test_news_migrations_idempotent_seeding_and_sync_against_real_postgres() -> None:
    async_url = _normalize_asyncpg_url(_TEST_DATABASE_URL)

    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", async_url)
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")

    now = datetime.now(UTC)
    pub_date = now.strftime("%a, %d %b %Y %H:%M:%S GMT")
    sample_body = (
        "Deterministic RSS payload with enough body length to avoid secondary fetch "
        "across external networks during PostgreSQL integration testing and verify "
        "XSS stripping alongside 64-bit SimHash near-duplicate rejection."
    )
    sample_rss = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>OpenAI News</title>
        <item>
          <title>Postgres Real Integration Verification Release</title>
          <link>https://openai.com/news/pg-integration-test?utm_source=rss</link>
          <pubDate>{pub_date}</pubDate>
          <description>
            &lt;p&gt;{sample_body}&lt;/p&gt;&lt;script&gt;alert('xss')&lt;/script&gt;
          </description>
        </item>
        <item>
          <title>Postgres Real Integration Verification Release</title>
          <link>https://mirror.example.com/pg-integration-copy</link>
          <pubDate>{pub_date}</pubDate>
          <description>&lt;p&gt;{sample_body}!&lt;/p&gt;</description>
        </item>
      </channel>
    </rss>"""

    llm_payload = {
        "is_ai_related": True,
        "importance_score": 8,
        "tags": ["postgres", "pgvector", "llm"],
        "summary": "Bài kiểm thử tích hợp PostgreSQL thật cho luồng tổng hợp tin AI.",
        "long_summary": "- Lưu trữ TIMESTAMPTZ và URL hash duy nhất.",
    }

    def transport_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://openai.com/news/rss.xml":
            return httpx.Response(200, text=sample_rss)
        if url.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "model": "llama-3.3-70b-versatile",
                    "choices": [{"message": {"content": json.dumps(llm_payload)}}],
                },
            )
        return httpx.Response(404)

    settings = make_test_settings(database_url=SecretStr(async_url))
    llm_settings = LlmSettings(
        _env_file=None,
        api_key=SecretStr("gsk_integration_test"),
    )

    async def _public_dns(_hostname: str) -> list[str]:
        return ["93.184.216.34"]

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport_handler)) as mock_http:
        rss_fetcher = RssSourceFetcher(http_client=mock_http, host_resolver=_public_dns)
        curator = NewsCurationWorkflow(
            llm_client=OpenAICompatibleLlmClient(settings=llm_settings, http_client=mock_http)
        )

        class _SingleSourceFetcher:
            async def fetch(
                self, source: SourceRecord, *, max_candidates: int
            ) -> list[FetchedCandidate]:
                if source.url != "https://openai.com/news/rss.xml":
                    return []
                return await rss_fetcher.fetch(source, max_candidates=max_candidates)

        app = create_app(
            settings=settings,
            llm_settings=llm_settings,
            news_fetchers={"rss": _SingleSourceFetcher()},
            news_curator=curator,
            source_url_validator=OutboundSourceUrlValidator(
                http_client=mock_http,
                host_resolver=_public_dns,
            ),
        )

        async with app.router.lifespan_context(app):
            inserted_again = await app.state.container.news_service.seed_default_sources()
            assert inserted_again == 0

            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://localhost",
            ) as cli:
                login_resp = await cli.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "owner@omnibrief.local",
                        "password": "correct-horse-battery-staple",
                    },
                )
                assert login_resp.status_code == 200

                first_sync = await cli.post("/api/v1/news/sync")
                assert first_sync.status_code == 200
                assert first_sync.json()["run"]["curated_count"] == 1
                assert first_sync.json()["run"]["deduplicated_count"] >= 1

                second_sync = await cli.post("/api/v1/news/sync")
                assert second_sync.status_code == 200
                assert second_sync.json()["run"]["deduplicated_count"] >= 2

                brief_resp = await cli.get("/api/v1/news/brief")
                assert brief_resp.status_code == 200
                assert brief_resp.json()["total"] == 1

                article_id = brief_resp.json()["articles"][0]["id"]
                detail_resp = await cli.get(f"/api/v1/news/articles/{article_id}")
                assert detail_resp.status_code == 200
                assert "alert" not in detail_resp.json()["raw_content"]
                assert "<script" not in detail_resp.json()["raw_content"]

                facade = NewsPublicFacade(app.state.container.news_service)
                actor = ActorContext(
                    user_id=DEFAULT_TEST_OWNER_ID,
                    email="owner@omnibrief.local",
                    auth_mode="cookie",
                )
                found = await facade.search_news(actor=actor, query="Postgres Real", limit=5)
                assert len(found) == 1
                assert len(DEFAULT_AI_RSS_SOURCES) == 16

                # Verify Source Management CRUD + SSRF 422 + unique URL 409 on real PostgreSQL
                bad_source = await cli.post(
                    "/api/v1/news/sources",
                    json={"name": "SSRF", "url": "http://169.254.169.254/latest/meta-data/"},
                )
                assert bad_source.status_code == 422
                assert bad_source.json()["code"] == "UNSAFE_SOURCE_URL"

                custom_resp = await cli.post(
                    "/api/v1/news/sources",
                    json={
                        "name": "Postgres Custom Feed",
                        "url": "https://custom-pg.example.com/rss.xml?utm_source=test",
                        "category": "Custom RSS",
                    },
                )
                assert custom_resp.status_code == 201
                custom_id = custom_resp.json()["id"]

                dup_resp = await cli.post(
                    "/api/v1/news/sources",
                    json={
                        "name": "Duplicate Custom Feed",
                        "url": "https://custom-pg.example.com/rss.xml",
                    },
                )
                assert dup_resp.status_code == 409
                assert dup_resp.json()["code"] == "DUPLICATE_SOURCE_URL"

                toggle_resp = await cli.patch(
                    f"/api/v1/news/sources/{custom_id}",
                    json={"is_enabled": False},
                )
                assert toggle_resp.status_code == 200
                assert toggle_resp.json()["is_enabled"] is False

                del_resp = await cli.delete(f"/api/v1/news/sources/{custom_id}")
                assert del_resp.status_code == 204
