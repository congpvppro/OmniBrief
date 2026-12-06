"""Regression tests for background sync, chunked persistence, rate-limit pacing, and deadlines."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.actor import ActorContext
from app.core.errors import LlmRateLimitError
from app.infrastructure.llm.client import OpenAICompatibleLlmClient
from app.main import create_app
from app.modules.news.curation import NewsCurationWorkflow
from app.modules.news.domain import canonicalize_url, compute_simhash, compute_url_hash
from app.modules.news.ports import (
    CurationInput,
    CurationResult,
    FetchedCandidate,
    SourceRecord,
)
from app.modules.news.service import NewsService
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)


class _StaticFetcher:
    def __init__(self, candidates: list[FetchedCandidate]) -> None:
        self._candidates = candidates

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        return [c for c in self._candidates if c.source_id == source.id][:max_candidates]


def _make_source() -> SourceRecord:
    return SourceRecord(
        id=uuid4(),
        name="OpenAI News",
        source_type="rss",
        url="https://openai.com/news/rss.xml",
        category="AI Labs",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )


def _make_candidate(
    source: SourceRecord, slug: str, title: str, minutes_ago: int
) -> FetchedCandidate:
    now = datetime.now(UTC)
    canonical = canonicalize_url(f"https://openai.com/news/{slug}")
    return FetchedCandidate(
        source_id=source.id,
        source_type=source.source_type,
        source_name=source.name,
        canonical_url=canonical,
        url_hash=compute_url_hash(canonical),
        title=title,
        raw_content=f"Technical intelligence article body for {title}.",
        simhash=compute_simhash(f"{title}-{slug}"),
        published_at=now - timedelta(minutes=minutes_ago),
        fetched_at=now,
    )


async def _login_owner(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_llm_client_raises_rate_limit_error_with_parsed_cooldown_headers() -> None:
    def retry_after_handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(429, headers={"Retry-After": "12.5"}, json={"error": "rate limit"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(retry_after_handler)) as http_client:
        client = OpenAICompatibleLlmClient(
            settings=make_test_llm_settings(max_retries=2),
            http_client=http_client,
        )
        with pytest.raises(LlmRateLimitError) as exc_info:
            await client.complete_json(messages=[{"role": "user", "content": "ping"}])
        assert exc_info.value.retry_after_seconds == pytest.approx(12.5)

    def groq_reset_handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(
            429,
            headers={"x-ratelimit-reset-tokens": "1m15s"},
            json={"error": "tpm limit"},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(groq_reset_handler)) as http_client:
        client = OpenAICompatibleLlmClient(
            settings=make_test_llm_settings(max_retries=1),
            http_client=http_client,
        )
        with pytest.raises(LlmRateLimitError) as exc_info:
            await client.complete_json(messages=[{"role": "user", "content": "ping"}])
        assert exc_info.value.retry_after_seconds == pytest.approx(75.0)


@pytest.mark.asyncio
async def test_chunked_sync_persists_before_cooldown_and_recovers_after_429() -> None:
    source = _make_source()
    candidates = [
        _make_candidate(source, "alpha-1", "Alpha Reasoning Release", 5),
        _make_candidate(source, "beta-2", "Beta Sparse Kernel", 10),
        _make_candidate(source, "gamma-3", "Gamma Agent Benchmark", 15),
    ]
    repo = InMemoryNewsRepository([source])
    beta_attempts = 0
    articles_saved_when_beta_restarted: list[int] = []

    class _RateLimitedOnceCurator:
        async def curate(self, candidate: CurationInput) -> CurationResult:
            nonlocal beta_attempts
            if candidate.title == "Beta Sparse Kernel":
                beta_attempts += 1
                if beta_attempts == 1:
                    raise LlmRateLimitError("HTTP 429", retry_after_seconds=0.05)
                articles_saved_when_beta_restarted.append(len(repo.articles))
            return CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("ai",),
                summary=f"Tóm tắt cho {candidate.title}.",
                long_summary=None,
            )

    service = NewsService(
        repository=repo,
        fetchers={"rss": _StaticFetcher(candidates)},
        curator=_RateLimitedOnceCurator(),
        settings=make_test_settings(news_sync_timeout_seconds=10.0),
        llm_settings=make_test_llm_settings(max_concurrency=2),
        rate_limit_default_cooldown_seconds=0.02,
        rate_limit_min_cooldown_seconds=0.02,
        rate_limit_max_cooldown_seconds=0.05,
        curation_reserve_seconds=1.0,
    )

    result = await service.sync_sources(
        actor=ActorContext(
            user_id=DEFAULT_TEST_OWNER_ID,
            email="owner@omnibrief.local",
            auth_mode="cookie",
        )
    )

    # Alpha from chunk 1 had already been saved into DB BEFORE Beta ran again after cooldown.
    assert articles_saved_when_beta_restarted == [1]
    assert beta_attempts == 2
    assert result.run.status == "completed"
    assert result.run.curated_count == 3
    assert result.run.failed_count == 0
    assert len(repo.articles) == 3


@pytest.mark.asyncio
async def test_sync_curation_deadline_preserves_completed_chunks_without_500() -> None:
    source = _make_source()
    candidates = [
        _make_candidate(source, "fast-1", "Fast Article One", 5),
        _make_candidate(source, "slow-2", "Slow Hanging Article", 10),
    ]
    repo = InMemoryNewsRepository([source])

    class _SlowSecondCurator:
        async def curate(self, candidate: CurationInput) -> CurationResult:
            if candidate.title == "Slow Hanging Article":
                await asyncio.sleep(5.0)
            return CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("llm",),
                summary="Bài viết nhanh hoàn tất trước deadline.",
                long_summary=None,
            )

    service = NewsService(
        repository=repo,
        fetchers={"rss": _StaticFetcher(candidates)},
        curator=_SlowSecondCurator(),
        settings=make_test_settings(news_sync_timeout_seconds=0.35),
        llm_settings=make_test_llm_settings(max_concurrency=1),
        curation_reserve_seconds=0.1,
    )

    result = await service.sync_sources(
        actor=ActorContext(
            user_id=DEFAULT_TEST_OWNER_ID,
            email="owner@omnibrief.local",
            auth_mode="cookie",
        )
    )

    assert result.run.status == "completed"
    assert result.run.curated_count == 1
    assert result.run.dropped_count == 1
    assert len(repo.articles) == 1
    saved = next(iter(repo.articles.values()))
    assert saved.title == "Fast Article One"


@pytest.mark.asyncio
async def test_background_sync_api_streams_live_progress_handles_overlap_and_completes() -> None:
    source = _make_source()
    candidates = [
        _make_candidate(source, "bg-1", "Background First Release", 5),
        _make_candidate(source, "bg-2", "Background Second Release", 10),
    ]
    repo = InMemoryNewsRepository([source])
    second_started = asyncio.Event()
    allow_second = asyncio.Event()

    class _GatedCurator:
        async def curate(self, candidate: CurationInput) -> CurationResult:
            if candidate.title == "Background Second Release":
                second_started.set()
                await allow_second.wait()
            return CurationResult(
                is_ai_related=True,
                importance_score=9,
                tags=("agents",),
                summary=f"Tóm tắt tiếng Việt cho {candidate.title}.",
                long_summary="- Điểm nổi bật 1.",
            )

    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(max_concurrency=1),
        embedding_settings=make_test_embedding_settings(api_key=None),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={"rss": _StaticFetcher(candidates)},
        news_curator=_GatedCurator(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            start_resp = await cli.post("/api/v1/news/sync", json={"background": True})
            assert start_resp.status_code == 200
            start_body = start_resp.json()
            assert start_body["already_running"] is False
            assert start_body["run"]["status"] == "running"
            run_id = start_body["run"]["id"]

            await asyncio.wait_for(second_started.wait(), timeout=2.0)

            # Give chunk 1 persistence a brief tick to flush into repository.
            latest_body: dict[str, object] = {}
            for _ in range(20):
                latest_resp = await cli.get("/api/v1/news/sync/latest")
                assert latest_resp.status_code == 200
                latest_body = latest_resp.json()
                run_obj = latest_body["run"]
                assert isinstance(run_obj, dict)
                if run_obj["curated_count"] == 1:
                    break
                await asyncio.sleep(0.02)

            run_snapshot = latest_body["run"]
            assert isinstance(run_snapshot, dict)
            assert run_snapshot["id"] == run_id
            assert run_snapshot["status"] == "running"
            assert run_snapshot["queued_count"] == 2
            assert run_snapshot["processed_count"] == 1
            assert run_snapshot["curated_count"] == 1

            # Article 1 is already queryable in Daily Brief while sync is still running!
            mid_brief = await cli.get("/api/v1/news/brief")
            assert mid_brief.status_code == 200
            assert mid_brief.json()["total"] == 1
            assert mid_brief.json()["articles"][0]["title"] == "Background First Release"

            # Overlapping trigger returns the active run without spawning a duplicate sync.
            overlap_resp = await cli.post("/api/v1/news/sync", json={"background": True})
            assert overlap_resp.status_code == 200
            assert overlap_resp.json()["already_running"] is True
            assert overlap_resp.json()["run"]["id"] == run_id

            allow_second.set()

            final_run: dict[str, object] = {}
            for _ in range(40):
                poll = await cli.get("/api/v1/news/sync/latest")
                assert poll.status_code == 200
                candidate_run = poll.json()["run"]
                assert isinstance(candidate_run, dict)
                if candidate_run["status"] == "completed":
                    final_run = candidate_run
                    break
                await asyncio.sleep(0.02)

            assert final_run["status"] == "completed"
            assert final_run["curated_count"] == 2
            assert final_run["failed_count"] == 0

            done_brief = await cli.get("/api/v1/news/brief")
            assert done_brief.status_code == 200
            assert done_brief.json()["total"] == 2


@pytest.mark.asyncio
async def test_background_sync_api_fails_fast_when_llm_key_missing() -> None:
    repo = InMemoryNewsRepository([_make_source()])
    async with httpx.AsyncClient() as http_client:
        llm_client = OpenAICompatibleLlmClient(
            settings=make_test_llm_settings(api_key=None),
            http_client=http_client,
        )
        workflow = NewsCurationWorkflow(llm_client=llm_client)
        app = create_app(
            settings=make_test_settings(),
            llm_settings=make_test_llm_settings(api_key=None),
            embedding_settings=make_test_embedding_settings(api_key=None),
            db_health=FakeDatabaseHealthChecker(),
            news_repository=repo,
            news_fetchers={"rss": _StaticFetcher([])},
            news_curator=workflow,
        )
        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://localhost"
            ) as cli:
                await _login_owner(cli)
                resp = await cli.post("/api/v1/news/sync", json={"background": True})
                assert resp.status_code == 503
                assert resp.json()["code"] == "LLM_NOT_CONFIGURED"
