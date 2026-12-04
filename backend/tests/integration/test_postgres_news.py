"""Real PostgreSQL 16 + pgvector integration tests for News schema, seeding, and API."""

from __future__ import annotations

import asyncio
import json
import math
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.actor import ActorContext
from app.core.config import LlmSettings
from app.infrastructure.llm.client import OpenAICompatibleLlmClient
from app.main import create_app
from app.modules.news.curation import NewsCurationWorkflow
from app.modules.news.domain import (
    DEFAULT_AI_RSS_SOURCES,
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
)
from app.modules.news.embeddings import (
    NewsArticleEmbedder,
    OpenAICompatibleEmbeddingClient,
)
from app.modules.news.fetchers.github_trending import GithubTrendingSourceFetcher
from app.modules.news.fetchers.hacker_news import HackerNewsSourceFetcher
from app.modules.news.fetchers.hf_papers import HfPapersSourceFetcher
from app.modules.news.fetchers.rss import RssSourceFetcher
from app.modules.news.ports import FetchedCandidate, SourceRecord
from app.modules.news.public import NewsPublicFacade
from app.modules.news.service import OutboundSourceUrlValidator
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    make_test_embedding_settings,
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
            embedding_settings=make_test_embedding_settings(),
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

                dates_resp = await cli.get(
                    "/api/v1/news/brief/dates", params={"tz": "Asia/Ho_Chi_Minh"}
                )
                assert dates_resp.status_code == 200
                assert len(dates_resp.json()["dates"]) == 1
                assert dates_resp.json()["dates"][0]["count"] == 1

                filtered_resp = await cli.get(
                    "/api/v1/news/brief",
                    params={"category": "AI Labs", "tag": "pgvector", "q": "Postgres"},
                )
                assert filtered_resp.status_code == 200
                assert filtered_resp.json()["total"] == 1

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


def _pg_unit_vec(angle_deg: float, dims: int = 768) -> list[float]:
    rad = math.radians(angle_deg)
    vec = [0.0] * dims
    vec[0] = math.cos(rad)
    vec[1] = math.sin(rad)
    return vec


@pytest.mark.skipif(
    not _TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL not set; requires PostgreSQL 16 + pgvector",
)
async def test_pgvector_hnsw_stage2_semantic_dedup_and_missing_key_fallback() -> None:
    async_url = _normalize_asyncpg_url(_TEST_DATABASE_URL)

    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", async_url)
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")

    engine = create_async_engine(async_url)
    try:
        async with engine.connect() as conn:
            index_def = await conn.scalar(
                text(
                    "SELECT indexdef FROM pg_indexes "
                    "WHERE tablename = 'news_articles' "
                    "AND indexname = 'ix_news_articles_embedding_hnsw'"
                )
            )
            assert index_def is not None
            assert "USING hnsw" in index_def
            assert "vector_cosine_ops" in index_def
            await conn.execute(text("TRUNCATE TABLE news_articles, ingestion_runs CASCADE"))
            await conn.commit()
    finally:
        await engine.dispose()

    now = datetime.now(UTC)
    recent_pub = (now - timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S GMT")
    old_pub = (now - timedelta(hours=36)).strftime("%a, %d %b %Y %H:%M:%S GMT")

    openai_rss = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>OpenAI News</title>
      <item>
        <title>PGVector Primary Release</title>
        <link>https://openai.com/news/pgvec-primary</link>
        <pubDate>{recent_pub}</pubDate>
        <description>
          OpenAI released an engineering reasoning model for coding workflows.
        </description>
      </item>
      <item>
        <title>PGVector Older Anchor</title>
        <link>https://openai.com/news/pgvec-old-anchor</link>
        <pubDate>{old_pub}</pubDate>
        <description>Earlier benchmark report on distributed GPU clusters and kernels.</description>
      </item>
    </channel></rss>"""

    anthropic_rss = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Anthropic News</title>
      <item>
        <title>Anthropic Covers Primary Release</title>
        <link>https://www.anthropic.com/news/pgvec-sibling</link>
        <pubDate>{recent_pub}</pubDate>
        <description>
          Completely separate editorial coverage of the recent reasoning launch.
        </description>
      </item>
      <item>
        <title>Anthropic Mid-Sim Outside 24h</title>
        <link>https://www.anthropic.com/news/pgvec-outside-24h</link>
        <pubDate>{recent_pub}</pubDate>
        <description>
          Different perspective touching distributed GPU cluster scheduling.
        </description>
      </item>
      <item>
        <title>Anthropic High-Sim Outside 24h</title>
        <link>https://www.anthropic.com/news/pgvec-high-old-24h</link>
        <pubDate>{recent_pub}</pubDate>
        <description>
          Independent deep dive on distributed GPU cluster kernels matching earlier benchmark.
        </description>
      </item>
    </channel></rss>"""

    fallback_openai_rss = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>OpenAI News</title>
      <item>
        <title>PGVector No-Key Fallback Release</title>
        <link>https://openai.com/news/pgvec-no-key-fallback</link>
        <pubDate>{recent_pub}</pubDate>
        <description>
          Stage 1 ingestion works cleanly when EMBEDDING_API_KEY is unset.
        </description>
      </item>
    </channel></rss>"""

    rss_state = {"fallback_phase": False, "embedding_calls": 0}

    def transport_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://openai.com/news/rss.xml":
            return httpx.Response(
                200,
                text=fallback_openai_rss if rss_state["fallback_phase"] else openai_rss,
            )
        if url == "https://www.anthropic.com/news/rss.xml":
            return httpx.Response(
                200,
                text="<rss version='2.0'><channel></channel></rss>"
                if rss_state["fallback_phase"]
                else anthropic_rss,
            )
        if url.endswith("/chat/completions"):
            body = json.loads(request.content.decode("utf-8"))
            user_text = body["messages"][1]["content"]
            if "PGVector Primary Release" in user_text:
                payload = {
                    "is_ai_related": True,
                    "importance_score": 9,
                    "tags": ["reasoning"],
                    "summary": "PrimaryVec: Phát hành mô hình suy luận mới.",
                    "long_summary": "- Chi tiết.",
                }
            elif "PGVector Older Anchor" in user_text:
                payload = {
                    "is_ai_related": True,
                    "importance_score": 7,
                    "tags": ["gpu"],
                    "summary": "OldAnchorVec: Báo cáo cụm GPU phân tán.",
                    "long_summary": "- Chi tiết.",
                }
            elif "Anthropic Covers Primary Release" in user_text:
                payload = {
                    "is_ai_related": True,
                    "importance_score": 8,
                    "tags": ["reasoning"],
                    "summary": "SiblingVec: Anthropic đưa tin về mô hình suy luận.",
                    "long_summary": "- Chi tiết.",
                }
            elif "Anthropic High-Sim Outside 24h" in user_text:
                payload = {
                    "is_ai_related": True,
                    "importance_score": 8,
                    "tags": ["gpu"],
                    "summary": "HighOldVec: Phân tích chuyên sâu cụm GPU phân tán.",
                    "long_summary": "- Chi tiết.",
                }
            elif "PGVector No-Key Fallback Release" in user_text:
                payload = {
                    "is_ai_related": True,
                    "importance_score": 8,
                    "tags": ["fallback"],
                    "summary": "NoKeyVec: Chạy Stage 1 khi không có khóa embedding.",
                    "long_summary": None,
                }
            else:
                payload = {
                    "is_ai_related": True,
                    "importance_score": 6,
                    "tags": ["gpu"],
                    "summary": "MidOldVec: Phân tích lập lịch GPU phân tán.",
                    "long_summary": None,
                }
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps(payload)}}]},
            )
        if url.endswith("/embeddings"):
            if rss_state["fallback_phase"]:
                raise AssertionError("Embedder must not be called when EMBEDDING_API_KEY is None")
            rss_state["embedding_calls"] = int(rss_state["embedding_calls"]) + 1
            body = json.loads(request.content.decode("utf-8"))
            text_in = body["input"]
            if "PrimaryVec" in text_in:
                vec = _pg_unit_vec(0.0)
            elif "SiblingVec" in text_in:
                # 0.829 >= 0.80 within 24h of PrimaryVec
                vec = _pg_unit_vec(34.0)
            elif "OldAnchorVec" in text_in:
                vec = _pg_unit_vec(90.0)
            elif "HighOldVec" in text_in:
                # cos(20 deg) ~= 0.940 >= 0.85 against OldAnchorVec (36h old) -> merges > 24h!
                vec = _pg_unit_vec(70.0)
            else:
                # cos(34 deg) from 90 deg => 0.829 from OldAnchorVec (36h old, < 0.85)
                vec = _pg_unit_vec(124.0)
            return httpx.Response(200, json={"data": [{"embedding": vec, "index": 0}]})
        return httpx.Response(404)

    settings = make_test_settings(database_url=SecretStr(async_url))
    llm_settings = LlmSettings(_env_file=None, api_key=SecretStr("gsk_test"))
    emb_settings = make_test_embedding_settings(api_key="emb_test")

    async def _public_dns(_hostname: str) -> list[str]:
        return ["93.184.216.34"]

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport_handler)) as mock_http:
        rss_fetcher = RssSourceFetcher(http_client=mock_http, host_resolver=_public_dns)
        curator = NewsCurationWorkflow(
            llm_client=OpenAICompatibleLlmClient(settings=llm_settings, http_client=mock_http)
        )
        embedder = NewsArticleEmbedder(
            client=OpenAICompatibleEmbeddingClient(settings=emb_settings, http_client=mock_http)
        )

        class _TwoSourceFetcher:
            async def fetch(
                self, source: SourceRecord, *, max_candidates: int
            ) -> list[FetchedCandidate]:
                if source.url not in {
                    "https://openai.com/news/rss.xml",
                    "https://www.anthropic.com/news/rss.xml",
                }:
                    return []
                return await rss_fetcher.fetch(source, max_candidates=max_candidates)

        app = create_app(
            settings=settings,
            llm_settings=llm_settings,
            embedding_settings=emb_settings,
            news_fetchers={"rss": _TwoSourceFetcher()},
            news_curator=curator,
            news_embedder=embedder,
        )

        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://localhost"
            ) as cli:
                login_resp = await cli.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "owner@omnibrief.local",
                        "password": "correct-horse-battery-staple",
                    },
                )
                assert login_resp.status_code == 200

                sync_resp = await cli.post("/api/v1/news/sync")
                assert sync_resp.status_code == 200
                run_data = sync_resp.json()["run"]
                assert run_data["curated_count"] == 3
                assert run_data["deduplicated_count"] == 2

                brief = (await cli.get("/api/v1/news/brief")).json()
                assert brief["total"] == 3
                primary = next(
                    a for a in brief["articles"] if a["title"] == "PGVector Primary Release"
                )
                assert primary["signal_heat_count"] == 2
                assert primary["related_sources"][0]["source_name"] == "Anthropic News"

                old_anchor = next(
                    a for a in brief["articles"] if a["title"] == "PGVector Older Anchor"
                )
                assert old_anchor["signal_heat_count"] == 2
                assert (
                    old_anchor["related_sources"][0]["canonical_url"]
                    == "https://www.anthropic.com/news/pgvec-high-old-24h"
                )

                mid_old = next(
                    a for a in brief["articles"] if a["title"] == "Anthropic Mid-Sim Outside 24h"
                )
                assert mid_old["signal_heat_count"] == 1
                assert mid_old["related_sources"] == []

        # Part (b): missing EMBEDDING_API_KEY falls back cleanly to Stage 1 without calling embedder
        rss_state["fallback_phase"] = True
        calls_before_fallback = int(rss_state["embedding_calls"])
        no_key_embedder = NewsArticleEmbedder(
            client=OpenAICompatibleEmbeddingClient(
                settings=make_test_embedding_settings(api_key=None),
                http_client=mock_http,
            )
        )
        fallback_app = create_app(
            settings=settings,
            llm_settings=llm_settings,
            embedding_settings=make_test_embedding_settings(api_key=None),
            news_fetchers={"rss": _TwoSourceFetcher()},
            news_curator=curator,
            news_embedder=no_key_embedder,
        )
        async with fallback_app.router.lifespan_context(fallback_app):
            async with AsyncClient(
                transport=ASGITransport(app=fallback_app), base_url="http://localhost"
            ) as cli:
                login_resp = await cli.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "owner@omnibrief.local",
                        "password": "correct-horse-battery-staple",
                    },
                )
                assert login_resp.status_code == 200

                fallback_sync = await cli.post("/api/v1/news/sync")
                assert fallback_sync.status_code == 200
                fallback_run = fallback_sync.json()["run"]
                assert fallback_run["status"] == "completed"
                assert fallback_run["curated_count"] == 1
                assert int(rss_state["embedding_calls"]) == calls_before_fallback

                brief_after = (await cli.get("/api/v1/news/brief")).json()
                assert brief_after["total"] == 4
                fallback_article = next(
                    a
                    for a in brief_after["articles"]
                    if a["title"] == "PGVector No-Key Fallback Release"
                )
                assert fallback_article["signal_heat_count"] == 1


@pytest.mark.skipif(
    not _TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL not set; requires PostgreSQL 16 + pgvector",
)
async def test_multi_source_engagement_gates_and_trending_repos_against_real_postgres() -> None:
    async_url = _normalize_asyncpg_url(_TEST_DATABASE_URL)

    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", async_url)
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")

    engine = create_async_engine(async_url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("TRUNCATE TABLE news_articles, ingestion_runs CASCADE"))
            await conn.commit()
    finally:
        await engine.dispose()

    now = datetime.now(UTC)
    now_iso = now.isoformat().replace("+00:00", "Z")
    now_ts = int(now.timestamp())

    def transport_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://huggingface.co/api/daily_papers":
            return httpx.Response(
                200,
                json=[
                    {
                        "paper": {
                            "id": "2612.09001",
                            "title": "PG Multi-Source Paper",
                            "summary": "Paper abstract for PostgreSQL multi-source test.",
                            "publishedAt": now_iso,
                            "upvotes": 45,
                        },
                        "numComments": 6,
                    }
                ],
            )
        if url == "https://hacker-news.firebaseio.com/v0/topstories.json":
            return httpx.Response(200, json=[8801, 8802])
        if url == "https://hacker-news.firebaseio.com/v0/item/8801.json":
            return httpx.Response(
                200,
                json={
                    "id": 8801,
                    "type": "story",
                    "title": "PG High-Signal HN Story",
                    "url": "https://example.com/pg-hn",
                    "score": 120,
                    "descendants": 30,
                    "time": now_ts,
                },
            )
        if url == "https://hacker-news.firebaseio.com/v0/item/8802.json":
            return httpx.Response(
                200,
                json={
                    "id": 8802,
                    "type": "story",
                    "title": "PG Low-Signal HN Story",
                    "url": "https://example.com/pg-hn-low",
                    "score": 5,
                    "descendants": 1,
                    "time": now_ts,
                },
            )
        if url == "https://example.com/pg-hn":
            return httpx.Response(
                200, text="<html><body><article><p>HN body</p></article></body></html>"
            )
        if url == "https://github.com/trending?since=daily":
            return httpx.Response(
                200,
                text="""
                <html><body>
                  <article class="Box-row">
                    <h2><a href="/acme-ai/pg-repo">acme-ai / pg-repo</a></h2>
                    <p>Trending repo for real Postgres facade verification.</p>
                    <span itemprop="programmingLanguage">Python</span>
                    <a href="/acme-ai/pg-repo/stargazers">2,500</a>
                    <a href="/acme-ai/pg-repo/forks">180</a>
                    <span class="d-inline-block float-sm-right">250 stars today</span>
                  </article>
                </body></html>
                """,
            )
        if url == "https://raw.githubusercontent.com/acme-ai/pg-repo/HEAD/README.md":
            return httpx.Response(200, text="# PG Repo\nTrending repo README.")
        if url.endswith("/chat/completions"):
            body = json.loads(request.content.decode("utf-8"))
            user_text = body["messages"][1]["content"]
            payload = {
                "is_ai_related": True,
                "importance_score": 8,
                "tags": ["multi-source"],
                "summary": f"Tóm tắt: {user_text.splitlines()[2][:60]}",
                "long_summary": "- Ý chính.",
            }
            return httpx.Response(
                200, json={"choices": [{"message": {"content": json.dumps(payload)}}]}
            )
        return httpx.Response(404)

    settings = make_test_settings(database_url=SecretStr(async_url))
    llm_settings = LlmSettings(_env_file=None, api_key=SecretStr("gsk_pg_multi"))

    async def _public_dns(_hostname: str) -> list[str]:
        return ["93.184.216.34"]

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport_handler)) as mock_http:
        curator = NewsCurationWorkflow(
            llm_client=OpenAICompatibleLlmClient(settings=llm_settings, http_client=mock_http)
        )
        app = create_app(
            settings=settings,
            llm_settings=llm_settings,
            embedding_settings=make_test_embedding_settings(),
            news_fetchers={
                "hf_papers": HfPapersSourceFetcher(
                    http_client=mock_http,
                    min_upvotes=settings.news_hf_min_upvotes,
                    host_resolver=_public_dns,
                ),
                "hacker_news": HackerNewsSourceFetcher(
                    http_client=mock_http,
                    min_points=settings.news_hn_min_points,
                    min_comments=settings.news_hn_min_comments,
                    host_resolver=_public_dns,
                ),
                "github_trending": GithubTrendingSourceFetcher(
                    http_client=mock_http,
                    min_stars=settings.news_github_min_stars,
                    host_resolver=_public_dns,
                ),
            },
            news_curator=curator,
        )

        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://localhost"
            ) as cli:
                login_resp = await cli.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "owner@omnibrief.local",
                        "password": "correct-horse-battery-staple",
                    },
                )
                assert login_resp.status_code == 200

                sync_resp = await cli.post("/api/v1/news/sync")
                assert sync_resp.status_code == 200
                assert sync_resp.json()["run"]["curated_count"] == 3

                hn_resp = await cli.get("/api/v1/news/brief", params={"source_type": "hacker_news"})
                assert hn_resp.status_code == 200
                assert hn_resp.json()["total"] == 1
                assert hn_resp.json()["articles"][0]["metadata"]["points"] == 120

                facade = NewsPublicFacade(app.state.container.news_service)
                actor = ActorContext(
                    user_id=DEFAULT_TEST_OWNER_ID,
                    email="owner@omnibrief.local",
                    auth_mode="cookie",
                )
                repos = await facade.list_trending_repos(actor=actor, limit=5)
                assert len(repos) == 1
                assert repos[0].repo_full_name == "acme-ai/pg-repo"
                assert repos[0].stars == 2500
                assert repos[0].language == "Python"


@pytest.mark.skipif(
    not _TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL not set; requires PostgreSQL 16 + pgvector",
)
async def test_postgres_advisory_sync_lock_and_180_day_retention_purge() -> None:
    async_url = _normalize_asyncpg_url(_TEST_DATABASE_URL)

    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", async_url)
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")

    engine = create_async_engine(async_url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("TRUNCATE TABLE news_articles, ingestion_runs CASCADE"))
            await conn.commit()
    finally:
        await engine.dispose()

    started_event = asyncio.Event()
    release_event = asyncio.Event()

    class _BlockingPgFetcher:
        def __init__(self) -> None:
            self.calls = 0

        async def fetch(
            self, source: SourceRecord, *, max_candidates: int
        ) -> list[FetchedCandidate]:
            _ = max_candidates
            if source.url != "https://openai.com/news/rss.xml":
                return []
            self.calls += 1
            started_event.set()
            await release_event.wait()
            now = datetime.now(UTC)
            canonical = canonicalize_url("https://openai.com/news/pg-lock-article")
            return [
                FetchedCandidate(
                    source_id=source.id,
                    source_type=source.source_type,
                    source_name=source.name,
                    canonical_url=canonical,
                    url_hash=compute_url_hash(canonical),
                    title="Postgres Advisory Lock Article",
                    raw_content="Body verifying Postgres advisory lock.",
                    simhash=compute_simhash("Postgres Advisory Lock Article"),
                    published_at=now,
                    fetched_at=now,
                )
            ]

    def llm_transport(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/chat/completions"):
            payload = {
                "is_ai_related": True,
                "importance_score": 8,
                "tags": ["postgres"],
                "summary": "Bài kiểm thử khóa tư vấn PostgreSQL.",
                "long_summary": None,
            }
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps(payload)}}]},
            )
        return httpx.Response(404)

    settings = make_test_settings(database_url=SecretStr(async_url), news_retention_days=180)
    llm_settings = LlmSettings(_env_file=None, api_key=SecretStr("gsk_pg_lock"))
    blocking_fetcher = _BlockingPgFetcher()

    async with httpx.AsyncClient(transport=httpx.MockTransport(llm_transport)) as mock_http:
        curator = NewsCurationWorkflow(
            llm_client=OpenAICompatibleLlmClient(settings=llm_settings, http_client=mock_http)
        )
        app = create_app(
            settings=settings,
            llm_settings=llm_settings,
            embedding_settings=make_test_embedding_settings(),
            news_fetchers={"rss": blocking_fetcher},
            news_curator=curator,
        )

        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://localhost"
            ) as cli:
                login_resp = await cli.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "owner@omnibrief.local",
                        "password": "correct-horse-battery-staple",
                    },
                )
                assert login_resp.status_code == 200

                # Seed 179d (kept) and 181d (expired) articles directly in PostgreSQL
                now = datetime.now(UTC)
                kept_id = uuid4()
                expired_id = uuid4()
                pg_engine = create_async_engine(async_url)
                try:
                    async with pg_engine.begin() as conn:
                        for art_id, title, age_days in (
                            (kept_id, "PG Kept 179d", 179),
                            (expired_id, "PG Expired 181d", 181),
                        ):
                            ts = now - timedelta(days=age_days)
                            url = f"https://example.com/pg-retention/{age_days}"
                            await conn.execute(
                                text(
                                    "INSERT INTO news_articles ("
                                    "id, source_type, source_name, canonical_url, url_hash, "
                                    "simhash, title, raw_content, summary, tags, "
                                    "importance_score, signal_heat_count, "
                                    "related_sources_json, metadata_json, "
                                    "published_at, fetched_at"
                                    ") VALUES ("
                                    ":id, 'rss', 'OpenAI News', :url, :url_hash, :simhash, "
                                    ":title, 'Body', 'Tóm tắt', ARRAY['ai'], 7, 1, '[]'::jsonb, "
                                    "'{}'::jsonb, :ts, :ts)"
                                ),
                                {
                                    "id": art_id,
                                    "url": url,
                                    "url_hash": compute_url_hash(url),
                                    "simhash": compute_simhash(title),
                                    "title": title,
                                    "ts": ts,
                                },
                            )
                finally:
                    await pg_engine.dispose()

                # Trigger concurrent syncs under real PostgreSQL advisory lock
                first_task = asyncio.create_task(cli.post("/api/v1/news/sync"))
                await asyncio.wait_for(started_event.wait(), timeout=5.0)

                overlap_resp = await cli.post("/api/v1/news/sync")
                assert overlap_resp.status_code == 200
                assert overlap_resp.json()["already_running"] is True
                assert overlap_resp.json()["run"]["status"] == "running"

                release_event.set()
                first_resp = await first_task
                assert first_resp.status_code == 200
                assert first_resp.json()["already_running"] is False
                assert first_resp.json()["run"]["status"] == "completed"
                assert first_resp.json()["run"]["id"] == overlap_resp.json()["run"]["id"]
                assert blocking_fetcher.calls == 1

                # Verify 181d article purged while 179d article kept
                assert (await cli.get(f"/api/v1/news/articles/{kept_id}")).status_code == 200
                assert (await cli.get(f"/api/v1/news/articles/{expired_id}")).status_code == 404
