"""Deterministic self-contained FastAPI backend for Playwright E2E regression tests."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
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
    CurationInput,
    CurationResult,
    FetchedCandidate,
    SourceRecord,
)
from app.modules.news.service import OutboundSourceUrlValidator
from tests.conftest import (
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_llm_settings,
    make_test_settings,
)


class _DeterministicE2EFetcher:
    """Produces deterministic RSS candidates (including URL & SimHash duplicates) for E2E."""

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        now = datetime.now(UTC)
        if "custom-ai.example.com" in source.url:
            canonical = canonicalize_url("https://custom-ai.example.com/articles/custom-rss-signal")
            body = "Custom RSS source article verifying dynamic source management in OmniBrief."
            return [
                FetchedCandidate(
                    source_id=source.id,
                    source_type=source.source_type,
                    source_name=source.name,
                    canonical_url=canonical,
                    url_hash=compute_url_hash(canonical),
                    title="Custom RSS Signal Breakthrough",
                    raw_content=body,
                    simhash=compute_simhash(f"Custom RSS Signal Breakthrough\n{body}"),
                    published_at=now - timedelta(minutes=5),
                    fetched_at=now,
                )
            ][:max_candidates]

        if source.url != "https://openai.com/news/rss.xml":
            return []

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
        return CurationResult(
            is_ai_related=True,
            importance_score=6,
            tags=("evals", "agents"),
            summary="Hướng dẫn xây dựng bộ kiểm thử ổn định cho AI agent theo từng seam.",
            long_summary=None,
        )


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
    asyncio.run(repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES))
    probe_client = httpx.AsyncClient(transport=httpx.MockTransport(_e2e_mock_transport))
    url_validator = OutboundSourceUrlValidator(
        http_client=probe_client,
        host_resolver=_e2e_dns_resolver,
    )

    app = create_app(
        settings=make_test_settings(env="development", dev_auto_login=False),
        llm_settings=make_test_llm_settings(),
        db_health=FakeDatabaseHealthChecker(ok=True, pgvector_enabled=True),
        news_repository=repo,
        news_fetchers={"rss": _DeterministicE2EFetcher()},
        news_curator=_DeterministicE2ECurator(),
        source_url_validator=url_validator,
    )

    test_router = APIRouter(prefix="/api/v1/test")

    @test_router.post("/reset")
    async def reset_e2e_state() -> dict[str, str]:
        repo.articles.clear()
        repo.runs.clear()
        repo.sources.clear()
        await repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES)
        return {"status": "reset"}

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
