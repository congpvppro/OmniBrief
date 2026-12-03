"""Deterministic self-contained FastAPI backend for Playwright E2E regression tests."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from datetime import UTC, datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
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
    ArticleRecord,
    CurationInput,
    CurationResult,
    FetchedCandidate,
    IngestionRunRecord,
    SourceRecord,
)
from app.modules.news.service import OutboundSourceUrlValidator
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

        if "custom-ai.example.com" in source.url:
            raw_items = [
                (
                    "Custom RSS Signal Breakthrough",
                    "https://custom-ai.example.com/articles/custom-rss-signal",
                    "Custom RSS source article verifying dynamic source management in OmniBrief.",
                    now - timedelta(minutes=5),
                )
            ]
        elif source.url == "https://openai.com/news/rss.xml":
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
        if "Custom RSS" in candidate.title:
            return CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("custom-rss", "inference"),
                summary="Nguồn RSS tùy chỉnh vừa ghi nhận đột phá tối ưu suy luận.",
                long_summary=None,
            )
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


def _e2e_mock_transport(request: httpx.Request) -> httpx.Response:
    if str(request.url) == "https://redirect-ssrf.example.com/feed.xml":
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
    return httpx.Response(200, text="<rss/>")


async def _e2e_dns_resolver(hostname: str) -> list[str]:
    if hostname.startswith("internal-dns."):
        return ["10.0.0.5"]
    return ["93.184.216.34"]


def build_e2e_app() -> object:
    """Construct the E2E app with an isolated in-memory repository and test reset route."""
    repo = InMemoryNewsRepository()
    state = {"scenario": "baseline"}
    asyncio.run(repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES))
    probe_client = httpx.AsyncClient(transport=httpx.MockTransport(_e2e_mock_transport))
    url_validator = OutboundSourceUrlValidator(
        http_client=probe_client,
        host_resolver=_e2e_dns_resolver,
    )

    app = create_app(
        settings=make_test_settings(env="development", dev_auto_login=False),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(api_key=None),
        db_health=FakeDatabaseHealthChecker(ok=True, pgvector_enabled=True),
        news_repository=repo,
        news_fetchers={"rss": _DeterministicE2EFetcher(state)},
        news_curator=_DeterministicE2ECurator(),
        news_embedder=_DeterministicE2EEmbedder(state),
        source_url_validator=url_validator,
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

    @test_router.post("/start-background-sync")
    async def start_background_sync() -> dict[str, str]:
        run = IngestionRunRecord(
            id=uuid4(),
            trigger_type="scheduled",
            status="running",
            fetched_count=0,
            deduplicated_count=0,
            curated_count=0,
            dropped_count=0,
            failed_count=0,
            error_summary=None,
            started_at=datetime.now(UTC),
            finished_at=None,
        )
        repo.runs.append(run)
        return {"run_id": str(run.id)}

    @test_router.post("/complete-active-sync")
    async def complete_active_sync() -> dict[str, str]:
        now = datetime.now(UTC)
        openai_src = next(
            (src for src in repo.sources.values() if src.name == "OpenAI News"),
            next(iter(repo.sources.values())),
        )
        scheduled_url = "https://openai.com/news/scheduled-background-sync"
        article = ArticleRecord(
            id=uuid4(),
            source_id=openai_src.id,
            source_type=openai_src.source_type,
            source_name=openai_src.name,
            canonical_url=scheduled_url,
            url_hash=compute_url_hash(scheduled_url),
            simhash=compute_simhash("Scheduled Background Sync Article"),
            title="Scheduled Background Sync Article",
            raw_content="Automated 3-hour scheduler collected and curated this article.",
            summary="Lịch đồng bộ tự động 3 giờ vừa cập nhật bài viết mới.",
            long_summary="- Đồng bộ định kỳ không trùng lặp.",
            tags=("scheduler", "automation"),
            importance_score=9,
            signal_heat_count=1,
            related_sources_json=(),
            metadata_json={},
            published_at=now,
            fetched_at=now,
        )
        repo.articles[article.id] = article

        active_run = next((r for r in reversed(repo.runs) if r.status == "running"), None)
        if active_run is not None:
            completed = await repo.complete_ingestion_run(
                active_run.id,
                fetched_count=1,
                deduplicated_count=0,
                curated_count=1,
                dropped_count=0,
                failed_count=0,
            )
            return {"run_id": str(completed.id), "article_id": str(article.id)}
        return {"run_id": "", "article_id": str(article.id)}

    @test_router.post("/seed-retention")
    async def seed_retention_articles() -> dict[str, str]:
        now = datetime.now(UTC)
        openai_src = next(
            (src for src in repo.sources.values() if src.name == "OpenAI News"),
            next(iter(repo.sources.values())),
        )
        kept_ts = now - timedelta(days=179)
        expired_ts = now - timedelta(days=181)
        kept_url = "https://openai.com/news/retention-179d"
        expired_url = "https://openai.com/news/retention-181d"

        kept = ArticleRecord(
            id=uuid4(),
            source_id=openai_src.id,
            source_type=openai_src.source_type,
            source_name=openai_src.name,
            canonical_url=kept_url,
            url_hash=compute_url_hash(kept_url),
            simhash=compute_simhash("Retained 179-Day History Article"),
            title="Retained 179-Day History Article",
            raw_content="Historical content retained within the 180-day window.",
            summary="Bài viết 179 ngày vẫn được lưu giữ.",
            long_summary=None,
            tags=("retention",),
            importance_score=7,
            signal_heat_count=1,
            related_sources_json=(),
            metadata_json={},
            published_at=kept_ts,
            fetched_at=kept_ts,
        )
        expired = ArticleRecord(
            id=uuid4(),
            source_id=openai_src.id,
            source_type=openai_src.source_type,
            source_name=openai_src.name,
            canonical_url=expired_url,
            url_hash=compute_url_hash(expired_url),
            simhash=compute_simhash("Expired 181-Day History Article"),
            title="Expired 181-Day History Article",
            raw_content="Expired content older than 180 days.",
            summary="Bài viết 181 ngày cần được dọn dẹp.",
            long_summary=None,
            tags=("retention",),
            importance_score=7,
            signal_heat_count=1,
            related_sources_json=(),
            metadata_json={},
            published_at=expired_ts,
            fetched_at=expired_ts,
        )
        repo.articles[kept.id] = kept
        repo.articles[expired.id] = expired
        return {"kept_id": str(kept.id), "expired_id": str(expired.id)}

    @test_router.post("/seed-ticket-03")
    async def seed_ticket_03_state() -> dict[str, object]:
        state["scenario"] = "baseline"
        repo.articles.clear()
        repo.embeddings.clear()
        repo.runs.clear()
        repo.sources.clear()
        await repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES)

        by_name = {src.name: src for src in repo.sources.values()}
        openai_src = by_name["OpenAI News"]
        simon_src = by_name["Simon Willison's Weblog"]
        bair_src = by_name["BAIR Blog"]

        owner_tz = ZoneInfo("Asia/Ho_Chi_Minh")
        now_utc = datetime.now(UTC)
        today_local = now_utc.astimezone(owner_tz).date()
        yesterday_local = today_local - timedelta(days=1)
        today_start_utc = datetime.combine(today_local, time.min, tzinfo=owner_tz).astimezone(UTC)
        today_noon_utc = datetime.combine(today_local, time(12, 0), tzinfo=owner_tz).astimezone(UTC)
        if now_utc >= today_noon_utc:
            art1_published_at = today_noon_utc
            art2_published_at = today_noon_utc - timedelta(hours=2)
        else:
            art1_published_at = max(
                today_start_utc + timedelta(seconds=10),
                now_utc - timedelta(seconds=30),
            )
            art2_published_at = today_start_utc + timedelta(seconds=5)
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
                        "canonical_url": "https://arstechnica.com/ai/adaptive-reasoning",
                    },
                ),
                metadata_json={},
                published_at=art1_published_at,
                fetched_at=art1_published_at,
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
                published_at=art2_published_at,
                fetched_at=art1_published_at,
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
