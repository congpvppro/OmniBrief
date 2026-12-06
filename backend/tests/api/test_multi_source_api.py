"""API, bootstrap, seeding, and facade tests for multi-source ingestion and browsing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.bootstrap import build_container
from app.core.actor import ActorContext
from app.main import create_app
from app.modules.news.domain import (
    DEFAULT_AI_RSS_SOURCES,
    DEFAULT_MULTI_SOURCE_SEEDS,
    DEFAULT_NEWS_SOURCES,
    DEFAULT_PHASE15_SOURCES,
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
)
from app.modules.news.ports import (
    CurationInput,
    CurationResult,
    FetchedCandidate,
    SourceFetcher,
    SourceRecord,
)
from app.modules.news.public import NewsPublicFacade
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)


class _ScriptedFetcher:
    def __init__(self, by_source_type: dict[str, list[FetchedCandidate]]) -> None:
        self._by_source_type = by_source_type

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        return [
            item
            for item in self._by_source_type.get(source.source_type, [])
            if item.source_id == source.id
        ][:max_candidates]


class _ScriptedCurator:
    def __init__(self, mapping: dict[str, CurationResult]) -> None:
        self.calls: list[str] = []
        self._mapping = mapping

    async def curate(self, candidate: CurationInput) -> CurationResult:
        self.calls.append(candidate.title)
        return self._mapping[candidate.title]


async def _login_owner(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200


def test_settings_and_bootstrap_wire_all_four_source_fetchers_and_seeds() -> None:
    settings = make_test_settings()
    assert settings.news_hn_min_points >= 1
    assert settings.news_hn_min_comments >= 1
    assert settings.news_hf_min_upvotes >= 0
    assert settings.news_github_min_stars >= 0

    assert len(DEFAULT_AI_RSS_SOURCES) == 16
    assert {seed.source_type for seed in DEFAULT_MULTI_SOURCE_SEEDS} == {
        "hf_papers",
        "hacker_news",
        "github_trending",
    }
    assert {seed.source_type for seed in DEFAULT_PHASE15_SOURCES} == {
        "youtube",
        "reddit",
        "x_kol",
    }
    assert len(DEFAULT_NEWS_SOURCES) == (
        len(DEFAULT_AI_RSS_SOURCES) + len(DEFAULT_MULTI_SOURCE_SEEDS) + len(DEFAULT_PHASE15_SOURCES)
    )

    container = build_container(
        settings=settings,
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(api_key=None),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
    )
    assert set(container.news_service._fetchers.keys()) == {
        "rss",
        "hf_papers",
        "hacker_news",
        "github_trending",
        "youtube",
        "reddit",
        "x_kol",
    }


@pytest.mark.asyncio
async def test_multi_source_sync_filters_by_source_type_exposes_metadata_and_trending_repos() -> (
    None
):
    repo = InMemoryNewsRepository()
    inserted_first = await repo.seed_default_sources(DEFAULT_NEWS_SOURCES)
    inserted_second = await repo.seed_default_sources(DEFAULT_NEWS_SOURCES)
    assert inserted_first == len(DEFAULT_NEWS_SOURCES)
    assert inserted_second == 0

    by_type = {src.source_type: src for src in repo.sources.values()}
    rss_src = next(src for src in repo.sources.values() if src.name == "OpenAI News")
    hf_src = by_type["hf_papers"]
    hn_src = by_type["hacker_news"]
    gh_src = by_type["github_trending"]

    now = datetime.now(UTC)
    candidates_by_type: dict[str, list[FetchedCandidate]] = {
        "rss": [
            FetchedCandidate(
                source_id=rss_src.id,
                source_type="rss",
                source_name=rss_src.name,
                canonical_url=canonicalize_url("https://openai.com/news/multi-source-rss"),
                url_hash=compute_url_hash("https://openai.com/news/multi-source-rss"),
                title="OpenAI Multi-Source RSS Post",
                raw_content="Official blog release on adaptive model routing.",
                simhash=compute_simhash("OpenAI Multi-Source RSS Post"),
                published_at=now - timedelta(minutes=30),
                fetched_at=now,
            )
        ],
        "hf_papers": [
            FetchedCandidate(
                source_id=hf_src.id,
                source_type="hf_papers",
                source_name=hf_src.name,
                canonical_url=canonicalize_url("https://huggingface.co/papers/2612.04242"),
                url_hash=compute_url_hash("https://huggingface.co/papers/2612.04242"),
                title="Sparse Routing Transformers",
                raw_content="Abstract for Sparse Routing Transformers.",
                simhash=compute_simhash("Sparse Routing Transformers"),
                published_at=now - timedelta(minutes=20),
                fetched_at=now,
                metadata_json={
                    "upvotes": 94,
                    "comments": 14,
                    "paper_id": "2612.04242",
                    "arxiv_url": "https://arxiv.org/abs/2612.04242",
                },
            )
        ],
        "hacker_news": [
            FetchedCandidate(
                source_id=hn_src.id,
                source_type="hacker_news",
                source_name=hn_src.name,
                canonical_url=canonicalize_url("https://example.com/hn-inference-engine"),
                url_hash=compute_url_hash("https://example.com/hn-inference-engine"),
                title="Show HN: Zero-Copy KV Cache Engine",
                raw_content="Discussion and benchmark notes.",
                simhash=compute_simhash("Show HN: Zero-Copy KV Cache Engine"),
                published_at=now - timedelta(minutes=15),
                fetched_at=now,
                metadata_json={
                    "points": 215,
                    "comments": 64,
                    "discussion_url": "https://news.ycombinator.com/item?id=99001",
                    "hn_item_id": 99001,
                },
            )
        ],
        "github_trending": [
            FetchedCandidate(
                source_id=gh_src.id,
                source_type="github_trending",
                source_name=gh_src.name,
                canonical_url=canonicalize_url("https://github.com/acme-ai/kv-engine"),
                url_hash=compute_url_hash("https://github.com/acme-ai/kv-engine"),
                title="acme-ai/kv-engine",
                raw_content="README summary for kv-engine.",
                simhash=compute_simhash("acme-ai/kv-engine"),
                published_at=now - timedelta(minutes=10),
                fetched_at=now,
                metadata_json={
                    "repo_full_name": "acme-ai/kv-engine",
                    "language": "Python",
                    "stars": 8420,
                    "forks": 610,
                    "stars_today": 510,
                },
            )
        ],
    }

    shared_fetcher = _ScriptedFetcher(candidates_by_type)
    fetchers: dict[str, SourceFetcher] = {
        "rss": shared_fetcher,
        "hf_papers": shared_fetcher,
        "hacker_news": shared_fetcher,
        "github_trending": shared_fetcher,
    }
    curator = _ScriptedCurator(
        {
            "OpenAI Multi-Source RSS Post": CurationResult(
                is_ai_related=True,
                importance_score=7,
                tags=("routing",),
                summary="OpenAI chia sẻ kiến trúc điều phối mô hình mới.",
                long_summary=None,
            ),
            "Sparse Routing Transformers": CurationResult(
                is_ai_related=True,
                importance_score=9,
                tags=("transformers", "paper"),
                summary="Bài báo về cơ chế định tuyến thưa giúp giảm chi phí suy luận.",
                long_summary="- Giảm 40% FLOPs khi suy luận.",
            ),
            "Show HN: Zero-Copy KV Cache Engine": CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("kv-cache", "inference"),
                summary="Cộng đồng HN thảo luận engine KV cache zero-copy cho LLM.",
                long_summary="- Tối ưu bộ nhớ GPU khi phục vụ đồng thời.",
            ),
            "acme-ai/kv-engine": CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("open-source", "python"),
                summary="Repo mã nguồn mở Python triển khai KV cache hiệu năng cao.",
                long_summary="- Hỗ trợ CUDA và vLLM.",
            ),
        }
    )

    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(api_key=None),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers=fetchers,
        news_curator=curator,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            sync_resp = await cli.post("/api/v1/news/sync")
            assert sync_resp.status_code == 200
            assert sync_resp.json()["run"]["curated_count"] == 4

            brief_all = (await cli.get("/api/v1/news/brief")).json()
            assert brief_all["total"] == 4
            assert set(brief_all["facets"]["source_types"]) == {
                "rss",
                "hf_papers",
                "hacker_news",
                "github_trending",
            }

            hn_brief = (
                await cli.get("/api/v1/news/brief", params={"source_type": "hacker_news"})
            ).json()
            assert hn_brief["total"] == 1
            assert hn_brief["articles"][0]["metadata"]["points"] == 215
            assert hn_brief["articles"][0]["metadata"]["comments"] == 64
            assert (
                hn_brief["articles"][0]["metadata"]["discussion_url"]
                == "https://news.ycombinator.com/item?id=99001"
            )

            hf_brief = (
                await cli.get("/api/v1/news/brief", params={"source_type": "hf_papers"})
            ).json()
            assert hf_brief["total"] == 1
            assert hf_brief["articles"][0]["metadata"]["upvotes"] == 94

            gh_brief = (
                await cli.get("/api/v1/news/brief", params={"source_type": "github_trending"})
            ).json()
            assert gh_brief["total"] == 1
            assert gh_brief["articles"][0]["metadata"]["stars"] == 8420
            assert gh_brief["articles"][0]["metadata"]["language"] == "Python"

            detail_resp = await cli.get(f"/api/v1/news/articles/{hn_brief['articles'][0]['id']}")
            assert detail_resp.status_code == 200
            assert detail_resp.json()["metadata"]["points"] == 215

            facade = NewsPublicFacade(app.state.container.news_service)
            actor = ActorContext(
                user_id=DEFAULT_TEST_OWNER_ID,
                email="owner@omnibrief.local",
                auth_mode="cookie",
            )
            repos = await facade.list_trending_repos(actor=actor, limit=5)
            assert len(repos) == 1
            assert repos[0].repo_full_name == "acme-ai/kv-engine"
            assert repos[0].language == "Python"
            assert repos[0].stars == 8420
            assert repos[0].stars_today == 510
            assert repos[0].forks == 610
            assert uuid4() != repos[0].id
