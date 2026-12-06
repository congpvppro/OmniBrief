"""API and service tests for Stage 2 pgvector semantic dedup, Signal Heat, and fallback."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.modules.news.domain import canonicalize_url, compute_simhash, compute_url_hash
from app.modules.news.ports import (
    CurationInput,
    CurationResult,
    FetchedCandidate,
    SourceRecord,
)
from tests.conftest import (
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)


def _unit_vec_at_angle(angle_deg: float, dims: int = 768) -> list[float]:
    """Create a normalized vector in the (e0, e1) plane at `angle_deg` from e0."""
    rad = math.radians(angle_deg)
    vec = [0.0] * dims
    vec[0] = math.cos(rad)
    vec[1] = math.sin(rad)
    return vec


class _MultiSourceFakeFetcher:
    def __init__(self, candidates: list[FetchedCandidate]) -> None:
        self._candidates = candidates

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        return [c for c in self._candidates if c.source_id == source.id][:max_candidates]


class _ScriptedCurator:
    def __init__(self, mapping: dict[str, CurationResult]) -> None:
        self._mapping = mapping

    async def curate(self, candidate: CurationInput) -> CurationResult:
        return self._mapping[candidate.title]


class _ScriptedArticleEmbedder:
    def __init__(self, vectors_by_summary_prefix: dict[str, list[float]] | None) -> None:
        self._vectors = vectors_by_summary_prefix
        self.calls: list[str] = []

    @property
    def is_enabled(self) -> bool:
        return self._vectors is not None

    async def embed_article(self, *, summary: str, tags: Sequence[str]) -> list[float] | None:
        _ = tags
        if self._vectors is None:
            return None
        self.calls.append(summary)
        for prefix, vec in self._vectors.items():
            if summary.startswith(prefix):
                return vec
        return _unit_vec_at_angle(90.0)


def _make_source(name: str, url: str) -> SourceRecord:
    return SourceRecord(
        id=uuid4(),
        name=name,
        source_type="rss",
        url=url,
        category="AI Labs",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )


def _make_candidate(
    *,
    source: SourceRecord,
    title: str,
    url: str,
    body: str,
    published_at: datetime,
) -> FetchedCandidate:
    canonical = canonicalize_url(url)
    return FetchedCandidate(
        source_id=source.id,
        source_type=source.source_type,
        source_name=source.name,
        canonical_url=canonical,
        url_hash=compute_url_hash(canonical),
        title=title,
        raw_content=body,
        simhash=compute_simhash(f"{title}\n{body}"),
        published_at=published_at,
        fetched_at=datetime.now(UTC),
    )


async def _login_owner(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_stage2_semantic_dedup_merges_signal_heat_and_respects_24h_threshold() -> None:
    src_openai = _make_source("OpenAI News", "https://openai.com/news/rss.xml")
    src_tech = _make_source("MIT Technology Review AI", "https://www.technologyreview.com/feed")
    src_ars = _make_source("Ars Technica AI", "https://arstechnica.com/feed")

    now = datetime.now(UTC)
    # Angle 0 deg => primary vector
    # cos(25 deg) ~= 0.9063 >= 0.85 (merges regardless of age)
    # cos(34 deg) ~= 0.8290 >= 0.80 and < 0.85 (merges ONLY within 24h)
    # cos(40 deg) ~= 0.7660 < 0.80 (never merges)
    vec_primary = _unit_vec_at_angle(0.0)
    vec_high_sim = _unit_vec_at_angle(25.0)
    vec_mid_sim = _unit_vec_at_angle(34.0)

    candidates = [
        _make_candidate(
            source=src_openai,
            title="Primary Model Release",
            url="https://openai.com/news/model-x",
            body="OpenAI published weights and safety card for Model X across coding benchmarks.",
            published_at=now - timedelta(hours=30),
        ),
        _make_candidate(
            source=src_tech,
            title="Completely Different Headline About Model X",
            url="https://www.technologyreview.com/2026/12/model-x-analysis",
            body="Independent reporters reviewed the new release benchmarks and developer impact.",
            published_at=now - timedelta(hours=2),
        ),
        _make_candidate(
            source=src_ars,
            title="Old-Window Coverage Mid Similarity",
            url="https://arstechnica.com/ai/model-x-mid-sim",
            body=(
                "Distinct editorial perspective comparing enterprise deployment costs for Model X."
            ),
            published_at=now - timedelta(hours=1),
        ),
    ]

    curator = _ScriptedCurator(
        {
            "Primary Model Release": CurationResult(
                is_ai_related=True,
                importance_score=9,
                tags=("llm", "release"),
                summary="Primary summary: OpenAI phát hành Model X.",
                long_summary="- Chi tiết Model X.",
            ),
            "Completely Different Headline About Model X": CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("llm", "analysis"),
                summary="HighSim summary: Phân tích độc lập về Model X.",
                long_summary="- Đánh giá hiệu năng.",
            ),
            "Old-Window Coverage Mid Similarity": CurationResult(
                is_ai_related=True,
                importance_score=7,
                tags=("enterprise",),
                summary="MidSim summary: Góc nhìn chi phí triển khai Model X.",
                long_summary="- Phân tích chi phí.",
            ),
        }
    )

    embedder = _ScriptedArticleEmbedder(
        {
            "Primary summary": vec_primary,
            "HighSim summary": vec_high_sim,  # 0.906 >= 0.85 -> merges onto 30h-old primary!
            "MidSim summary": vec_mid_sim,  # 0.829 < 0.85 vs 30h-old primary -> NOT merged!
        }
    )

    repo = InMemoryNewsRepository([src_openai, src_tech, src_ars])
    app = create_app(
        settings=make_test_settings(news_freshness_hours=72),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={"rss": _MultiSourceFakeFetcher(candidates)},
        news_curator=curator,
        news_embedder=embedder,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            sync_resp = await cli.post("/api/v1/news/sync")
            assert sync_resp.status_code == 200
            run_data = sync_resp.json()["run"]
            assert run_data["status"] == "completed"
            assert run_data["fetched_count"] == 3
            assert run_data["curated_count"] == 2
            assert run_data["deduplicated_count"] == 1

            brief_resp = await cli.get("/api/v1/news/brief")
            assert brief_resp.status_code == 200
            articles = brief_resp.json()["articles"]
            assert len(articles) == 2

            primary = next(a for a in articles if a["title"] == "Primary Model Release")
            assert primary["signal_heat_count"] == 2
            assert len(primary["related_sources"]) == 1
            assert primary["related_sources"][0]["source_name"] == "MIT Technology Review AI"
            assert (
                primary["related_sources"][0]["canonical_url"]
                == "https://www.technologyreview.com/2026/12/model-x-analysis"
            )

            detail_resp = await cli.get(f"/api/v1/news/articles/{primary['id']}")
            assert detail_resp.status_code == 200
            assert detail_resp.json()["signal_heat_count"] == 2
            assert len(detail_resp.json()["related_sources"]) == 1


@pytest.mark.asyncio
async def test_stage2_merges_at_080_within_24h_and_dedups_related_sources() -> None:
    src_a = _make_source("OpenAI News", "https://openai.com/news/rss.xml")
    src_b = _make_source("Anthropic News", "https://www.anthropic.com/news/rss.xml")
    now = datetime.now(UTC)

    candidates = [
        _make_candidate(
            source=src_a,
            title="Recent Primary Announcement",
            url="https://openai.com/news/safety-standard",
            body="OpenAI announced a shared frontier evaluation standard for reasoning systems.",
            published_at=now - timedelta(hours=4),
        ),
        _make_candidate(
            source=src_b,
            title="Sibling Coverage Within 24h",
            url="https://www.anthropic.com/news/safety-standard-join",
            body="Anthropic joined the shared evaluation benchmark for agent safety checks.",
            published_at=now - timedelta(hours=1),
        ),
    ]

    curator = _ScriptedCurator(
        {
            "Recent Primary Announcement": CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("safety",),
                summary="Primary24h: Công bố tiêu chuẩn đánh giá an toàn.",
                long_summary="- Chi tiết.",
            ),
            "Sibling Coverage Within 24h": CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("safety",),
                summary="Sibling24h: Anthropic tham gia chuẩn đánh giá mới.",
                long_summary="- Chi tiết.",
            ),
        }
    )
    # cos(34 deg) ~= 0.829 >= 0.80 within 24h -> merges!
    embedder = _ScriptedArticleEmbedder(
        {
            "Primary24h": _unit_vec_at_angle(0.0),
            "Sibling24h": _unit_vec_at_angle(34.0),
        }
    )

    repo = InMemoryNewsRepository([src_a, src_b])
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={"rss": _MultiSourceFakeFetcher(candidates)},
        news_curator=curator,
        news_embedder=embedder,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            resp = await cli.post("/api/v1/news/sync")
            assert resp.status_code == 200
            assert resp.json()["run"]["curated_count"] == 1
            assert resp.json()["run"]["deduplicated_count"] == 1

            brief = (await cli.get("/api/v1/news/brief")).json()
            assert brief["total"] == 1
            assert brief["articles"][0]["signal_heat_count"] == 2
            assert brief["articles"][0]["related_sources"][0]["source_name"] == "Anthropic News"


@pytest.mark.asyncio
async def test_missing_embedding_key_gracefully_falls_back_to_stage1_without_failing() -> None:
    src_a = _make_source("OpenAI News", "https://openai.com/news/rss.xml")
    src_b = _make_source("Anthropic News", "https://www.anthropic.com/news/rss.xml")
    now = datetime.now(UTC)

    candidates = [
        _make_candidate(
            source=src_a,
            title="Event Covered By Source A",
            url="https://openai.com/news/event-a",
            body="First distinct wording describing the industry AI benchmark update.",
            published_at=now,
        ),
        _make_candidate(
            source=src_b,
            title="Event Covered By Source B",
            url="https://www.anthropic.com/news/event-b",
            body="Second completely different wording about the same industry milestone.",
            published_at=now,
        ),
    ]

    curator = _ScriptedCurator(
        {
            "Event Covered By Source A": CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("llm",),
                summary="Tóm tắt A.",
                long_summary="- Ý chính A.",
            ),
            "Event Covered By Source B": CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("llm",),
                summary="Tóm tắt B.",
                long_summary="- Ý chính B.",
            ),
        }
    )

    repo = InMemoryNewsRepository([src_a, src_b])
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(api_key=None),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={"rss": _MultiSourceFakeFetcher(candidates)},
        news_curator=curator,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            sync_resp = await cli.post("/api/v1/news/sync")
            assert sync_resp.status_code == 200
            run_data = sync_resp.json()["run"]
            assert run_data["status"] == "completed"
            assert run_data["curated_count"] == 2
            assert run_data["deduplicated_count"] == 0

            brief = (await cli.get("/api/v1/news/brief")).json()
            assert brief["total"] == 2
            assert all(item["signal_heat_count"] == 1 for item in brief["articles"])
            assert all(item["related_sources"] == [] for item in brief["articles"])
