"""Deterministic self-contained FastAPI backend for Playwright E2E regression tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import uvicorn
from fastapi import APIRouter

from app.main import create_app
from app.modules.news.domain import (
    DEFAULT_AI_RSS_SOURCES,
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
)
from app.modules.news.ports import (
    ArticleRecord,
    CurationInput,
    CurationResult,
    FetchedCandidate,
    SourceRecord,
)
from tests.conftest import (
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_llm_settings,
    make_test_settings,
)


class _DeterministicE2EFetcher:
    """Produces deterministic RSS candidates (including URL & SimHash duplicates) for E2E."""

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        if source.url != "https://openai.com/news/rss.xml":
            return []

        now = datetime.now(UTC)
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
        return CurationResult(
            is_ai_related=True,
            importance_score=6,
            tags=("evals", "agents"),
            summary="Hướng dẫn xây dựng bộ kiểm thử ổn định cho AI agent theo từng seam.",
            long_summary=None,
        )


def build_e2e_app() -> object:
    """Construct the E2E app with an isolated in-memory repository and test reset route."""
    repo = InMemoryNewsRepository()
    asyncio.run(repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES))

    app = create_app(
        settings=make_test_settings(env="development", dev_auto_login=False),
        llm_settings=make_test_llm_settings(),
        db_health=FakeDatabaseHealthChecker(ok=True, pgvector_enabled=True),
        news_repository=repo,
        news_fetchers={"rss": _DeterministicE2EFetcher()},
        news_curator=_DeterministicE2ECurator(),
    )

    test_router = APIRouter(prefix="/api/v1/test")

    @test_router.post("/reset")
    async def reset_e2e_state() -> dict[str, str]:
        repo.articles.clear()
        repo.runs.clear()
        repo.sources.clear()
        await repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES)
        return {"status": "reset"}

    @test_router.post("/seed-ticket-03")
    async def seed_ticket_03_state() -> dict[str, object]:
        repo.articles.clear()
        repo.runs.clear()
        repo.sources.clear()
        await repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES)

        by_name = {src.name: src for src in repo.sources.values()}
        openai_src = by_name["OpenAI News"]
        simon_src = by_name["Simon Willison's Weblog"]
        bair_src = by_name["BAIR Blog"]

        owner_tz = ZoneInfo("Asia/Ho_Chi_Minh")
        today_local = datetime.now(UTC).astimezone(owner_tz).date()
        yesterday_local = today_local - timedelta(days=1)
        today_noon_utc = datetime.combine(today_local, time(12, 0), tzinfo=owner_tz).astimezone(UTC)
        yesterday_noon_utc = datetime.combine(
            yesterday_local, time(12, 0), tzinfo=owner_tz
        ).astimezone(UTC)

        seeded = [
            ArticleRecord(
                id=uuid4(),
                source_id=openai_src.id,
                source_type=openai_src.source_type,
                source_name=openai_src.name,
                canonical_url="https://openai.com/news/adaptive-compute-e2e",
                url_hash=compute_url_hash("https://openai.com/news/adaptive-compute-e2e"),
                simhash=compute_simhash("Adaptive Compute Reasoning Release"),
                title="Adaptive Compute Reasoning Release",
                raw_content=(
                    "<script>window.__xssTriggered = true;</script>"
                    "<p>Full extracted technical analysis of adaptive compute kernels across "
                    "long-context coding benchmarks.</p>"
                    "<p>Second verified paragraph with 2 &lt; 3 math notation.</p>"
                ),
                summary="OpenAI công bố cơ chế adaptive compute giúp tăng độ chính xác suy luận.",
                long_summary=(
                    "- Cải thiện độ chính xác trên benchmark kỹ thuật.\n"
                    "- Giảm độ trễ phản hồi trong môi trường thực tế."
                ),
                tags=("reasoning", "llm"),
                importance_score=9,
                signal_heat_count=2,
                related_sources_json=(
                    {
                        "source_name": "Ars Technica AI",
                        "url": "https://arstechnica.com/ai/adaptive-reasoning",
                    },
                ),
                metadata_json={},
                published_at=today_noon_utc,
                fetched_at=today_noon_utc,
            ),
            ArticleRecord(
                id=uuid4(),
                source_id=simon_src.id,
                source_type=simon_src.source_type,
                source_name=simon_src.name,
                canonical_url="https://simonwillison.net/e2e/deterministic-evals",
                url_hash=compute_url_hash("https://simonwillison.net/e2e/deterministic-evals"),
                simhash=compute_simhash("Deterministic Agent Evals Guide"),
                title="Deterministic Agent Evals Guide",
                raw_content=(
                    "Detailed engineering walkthrough on deterministic agent evaluation suites."
                ),
                summary="Hướng dẫn xây dựng bộ kiểm thử ổn định cho AI agent theo từng seam.",
                long_summary=(
                    "- Tách external boundary bằng deterministic fake.\n"
                    "- Đo hành vi đầu cuối thay vì mock chi tiết nội bộ."
                ),
                tags=("evals", "agents"),
                importance_score=7,
                signal_heat_count=1,
                related_sources_json=(),
                metadata_json={},
                published_at=today_noon_utc - timedelta(hours=2),
                fetched_at=today_noon_utc,
            ),
            ArticleRecord(
                id=uuid4(),
                source_id=bair_src.id,
                source_type=bair_src.source_type,
                source_name=bair_src.name,
                canonical_url="https://bair.berkeley.edu/blog/sparse-attention-e2e",
                url_hash=compute_url_hash("https://bair.berkeley.edu/blog/sparse-attention-e2e"),
                simhash=compute_simhash("Sparse Attention Kernel Benchmarks"),
                title="Sparse Attention Kernel Benchmarks",
                raw_content=(
                    "Full benchmark notes from BAIR comparing sparse attention latency across GPUs."
                ),
                summary="Nhóm BAIR công bố benchmark kernel attention thưa giúp giảm bộ nhớ GPU.",
                long_summary=(
                    "- Giảm 45% mức dùng VRAM trên chuỗi dài.\n"
                    "- Tương thích trực tiếp với PyTorch compiler."
                ),
                tags=("kernels", "attention"),
                importance_score=8,
                signal_heat_count=1,
                related_sources_json=(),
                metadata_json={},
                published_at=yesterday_noon_utc,
                fetched_at=yesterday_noon_utc,
            ),
        ]
        for art in seeded:
            repo.articles[art.id] = art

        return {
            "status": "seeded",
            "today": today_local.isoformat(),
            "yesterday": yesterday_local.isoformat(),
        }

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
