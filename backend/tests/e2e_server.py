"""Deterministic self-contained FastAPI backend for Playwright E2E regression tests."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import uvicorn
from fastapi import APIRouter, Query

from app.main import create_app
from app.modules.news.domain import (
    DEFAULT_AI_RSS_SOURCES,
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
)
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


def _e2e_unit_vec(angle_deg: float, dims: int = 768) -> list[float]:
    rad = math.radians(angle_deg)
    vec = [0.0] * dims
    vec[0] = math.cos(rad)
    vec[1] = math.sin(rad)
    return vec


class _DeterministicE2EFetcher:
    """Produces deterministic RSS candidates (Stage 1 + optional Stage 2 Signal Heat) for E2E."""

    def __init__(self, state: dict[str, str]) -> None:
        self._state = state

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        now = datetime.now(UTC)
        raw_items: list[tuple[str, str, str, datetime]] = []

        if source.url == "https://openai.com/news/rss.xml":
            primary_body = (
                "OpenAI introduced an efficient adaptive compute transformer improving coding "
                "accuracy, long-context retrieval, and latency across production deployments."
            )
            near_dup_body = (
                "OpenAI introduced an efficient adaptive compute transformer improving coding "
                "accuracy, long-context retrieval and latency across production deployments!"
            )
            raw_items = [
                (
                    "Adaptive Compute Reasoning Release",
                    "https://openai.com/news/adaptive-reasoning?utm_source=rss",
                    primary_body,
                    now - timedelta(minutes=15),
                ),
                (
                    "Adaptive Compute Reasoning Release (Duplicate URL)",
                    "https://openai.com/news/adaptive-reasoning/",
                    "Duplicate canonical URL variant.",
                    now - timedelta(minutes=14),
                ),
                (
                    "Adaptive Compute Reasoning Release",
                    "https://mirror.example.com/adaptive-reasoning-copy",
                    near_dup_body,
                    now - timedelta(minutes=12),
                ),
                (
                    "Deterministic Agent Evals Guide",
                    "https://openai.com/news/deterministic-evals",
                    "Practical patterns for running deterministic behavioral agent evaluations.",
                    now - timedelta(hours=1),
                ),
            ]
        elif (
            self._state.get("scenario") == "signal_heat"
            and source.url == "https://www.anthropic.com/news/rss.xml"
        ):
            raw_items = [
                (
                    "Anthropic Joins Adaptive Reasoning Benchmark",
                    "https://www.anthropic.com/news/adaptive-reasoning-benchmark",
                    (
                        "Anthropic published independent verification benchmarks evaluating "
                        "adaptive reasoning throughput across multi-step enterprise workflows."
                    ),
                    now - timedelta(minutes=5),
                )
            ]

        candidates: list[FetchedCandidate] = []
        for title, url, body, published_at in raw_items[:max_candidates]:
            canonical = canonicalize_url(url)
            candidates.append(
                FetchedCandidate(
                    source_id=source.id,
                    source_type=source.source_type,
                    source_name=source.name,
                    canonical_url=canonical,
                    url_hash=compute_url_hash(canonical),
                    title=title,
                    raw_content=body,
                    simhash=compute_simhash(f"{title}\n{body}"),
                    published_at=published_at,
                    fetched_at=now,
                )
            )
        return candidates


class _DeterministicE2ECurator:
    """Returns predictable Vietnamese curation summaries without calling live LLM APIs."""

    async def curate(self, candidate: CurationInput) -> CurationResult:
        if "Adaptive Compute" in candidate.title:
            return CurationResult(
                is_ai_related=True,
                importance_score=9,
                tags=("reasoning", "llm"),
                summary="OpenAI công bố cơ chế adaptive compute giúp tăng độ chính xác suy luận.",
                long_summary=(
                    "- Cải thiện độ chính xác trên benchmark kỹ thuật.\n"
                    "- Giảm độ trễ phản hồi trong môi trường thực tế."
                ),
            )
        if "Adaptive Reasoning Benchmark" in candidate.title:
            return CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("reasoning", "benchmark"),
                summary="Anthropic tham gia chuẩn đánh giá cơ chế suy luận thích ứng.",
                long_summary="- Đánh giá độc lập cơ chế suy luận mới.",
            )
        return CurationResult(
            is_ai_related=True,
            importance_score=6,
            tags=("evals", "agents"),
            summary="Hướng dẫn xây dựng bộ kiểm thử ổn định cho AI agent theo từng seam.",
            long_summary=None,
        )


class _DeterministicE2EEmbedder:
    """Deterministic embeddings active only when scenario == 'signal_heat'."""

    def __init__(self, state: dict[str, str]) -> None:
        self._state = state

    @property
    def is_enabled(self) -> bool:
        return self._state.get("scenario") == "signal_heat"

    async def embed_article(self, *, summary: str, tags: Sequence[str]) -> list[float] | None:
        _ = tags
        if not self.is_enabled:
            return None
        if summary.startswith("OpenAI công bố cơ chế adaptive compute"):
            return _e2e_unit_vec(0.0)
        if summary.startswith("Anthropic tham gia chuẩn đánh giá"):
            return _e2e_unit_vec(15.0)
        return _e2e_unit_vec(90.0)


def build_e2e_app() -> object:
    """Construct the E2E app with an isolated in-memory repository and test reset route."""
    repo = InMemoryNewsRepository()
    state = {"scenario": "baseline"}
    asyncio.run(repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES))

    app = create_app(
        settings=make_test_settings(env="development", dev_auto_login=False),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(api_key=None),
        db_health=FakeDatabaseHealthChecker(ok=True, pgvector_enabled=True),
        news_repository=repo,
        news_fetchers={"rss": _DeterministicE2EFetcher(state)},
        news_curator=_DeterministicE2ECurator(),
        news_embedder=_DeterministicE2EEmbedder(state),
    )

    test_router = APIRouter(prefix="/api/v1/test")

    @test_router.post("/reset")
    async def reset_e2e_state(scenario: str = Query(default="baseline")) -> dict[str, str]:
        state["scenario"] = scenario
        repo.articles.clear()
        repo.embeddings.clear()
        repo.runs.clear()
        repo.sources.clear()
        await repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES)
        return {"status": "reset", "scenario": scenario}

    app.include_router(test_router)
    return app


def main() -> None:
    app = build_e2e_app()
    uvicorn.run(
        app,  # type: ignore[arg-type]
        host="127.0.0.1",
        port=8123,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
