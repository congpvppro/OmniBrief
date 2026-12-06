"""API and service tests for concurrent sync lock protection and 180-day retention."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.actor import ActorContext
from app.main import create_app
from app.modules.news.domain import canonicalize_url, compute_simhash, compute_url_hash
from app.modules.news.ports import (
    ArticleRecord,
    CurationInput,
    CurationResult,
    FetchedCandidate,
    IngestionRunRecord,
    SourceRecord,
)
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)


class _BlockingFetcher:
    """Pauses fetch until released so overlap requests can be tested deterministically."""

    def __init__(self, source: SourceRecord) -> None:
        self._source = source
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.fetch_calls = 0

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        _ = max_candidates
        if source.id != self._source.id:
            return []
        self.fetch_calls += 1
        self.started.set()
        await self.release.wait()
        now = datetime.now(UTC)
        canonical = canonicalize_url("https://openai.com/news/concurrent-lock-test")
        return [
            FetchedCandidate(
                source_id=source.id,
                source_type=source.source_type,
                source_name=source.name,
                canonical_url=canonical,
                url_hash=compute_url_hash(canonical),
                title="Concurrent Sync Lock Release",
                raw_content="Body text verifying single execution under lock.",
                simhash=compute_simhash("Concurrent Sync Lock Release"),
                published_at=now,
                fetched_at=now,
            )
        ]


class _StaticCurator:
    def __init__(self) -> None:
        self.calls = 0

    async def curate(self, candidate: CurationInput) -> CurationResult:
        _ = candidate
        self.calls += 1
        return CurationResult(
            is_ai_related=True,
            importance_score=8,
            tags=("lock",),
            summary="Kiểm thử khóa đồng thời khi đồng bộ tin.",
            long_summary=None,
        )


async def _login_owner(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_concurrent_sync_returns_active_run_without_double_ingestion() -> None:
    source = SourceRecord(
        id=uuid4(),
        name="OpenAI News",
        source_type="rss",
        url="https://openai.com/news/rss.xml",
        category="AI Labs",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )
    repo = InMemoryNewsRepository([source])
    fetcher = _BlockingFetcher(source)
    curator = _StaticCurator()

    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(api_key=None),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={"rss": fetcher},
        news_curator=curator,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            first_task = asyncio.create_task(cli.post("/api/v1/news/sync"))
            await asyncio.wait_for(fetcher.started.wait(), timeout=2.0)

            # While first sync is running, a second sync request must return active run immediately.
            overlap_resp = await cli.post("/api/v1/news/sync")
            assert overlap_resp.status_code == 200
            overlap_body = overlap_resp.json()
            assert overlap_body["already_running"] is True
            assert overlap_body["run"]["status"] == "running"

            latest_resp = await cli.get("/api/v1/news/sync/latest")
            assert latest_resp.status_code == 200
            assert latest_resp.json()["run"]["id"] == overlap_body["run"]["id"]
            assert latest_resp.json()["run"]["status"] == "running"

            fetcher.release.set()
            first_resp = await first_task
            assert first_resp.status_code == 200
            first_body = first_resp.json()
            assert first_body["already_running"] is False
            assert first_body["run"]["id"] == overlap_body["run"]["id"]
            assert first_body["run"]["status"] == "completed"
            assert first_body["run"]["curated_count"] == 1
            assert fetcher.fetch_calls == 1
            assert curator.calls == 1

            # After completion, a subsequent sync acquires the lock cleanly.
            next_resp = await cli.post("/api/v1/news/sync")
            assert next_resp.status_code == 200
            assert next_resp.json()["already_running"] is False
            assert next_resp.json()["run"]["id"] != first_body["run"]["id"]


@pytest.mark.asyncio
async def test_stale_running_run_is_recovered_while_fresh_running_run_blocks_overlap() -> None:
    repo = InMemoryNewsRepository()
    now = datetime.now(UTC)
    stale_run = IngestionRunRecord(
        id=uuid4(),
        trigger_type="scheduled",
        status="running",
        fetched_count=0,
        deduplicated_count=0,
        curated_count=0,
        dropped_count=0,
        failed_count=0,
        error_summary=None,
        started_at=now - timedelta(hours=2),
        finished_at=None,
    )
    repo.runs.append(stale_run)

    app = create_app(
        settings=make_test_settings(news_sync_timeout_seconds=120.0),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={},
        news_curator=_StaticCurator(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            # Stale running run is marked failed and new sync runs.
            resp = await cli.post("/api/v1/news/sync")
            assert resp.status_code == 200
            assert resp.json()["already_running"] is False
            assert resp.json()["run"]["status"] == "completed"
            recovered = next(r for r in repo.runs if r.id == stale_run.id)
            assert recovered.status == "failed"

            # Fresh running run blocks overlap even without in-process lock flag.
            fresh_run = IngestionRunRecord(
                id=uuid4(),
                trigger_type="scheduled",
                status="running",
                fetched_count=0,
                deduplicated_count=0,
                curated_count=0,
                dropped_count=0,
                failed_count=0,
                error_summary=None,
                started_at=datetime.now(UTC) - timedelta(seconds=10),
                finished_at=None,
            )
            repo.runs.append(fresh_run)
            overlap_resp = await cli.post("/api/v1/news/sync")
            assert overlap_resp.status_code == 200
            assert overlap_resp.json()["already_running"] is True
            assert overlap_resp.json()["run"]["id"] == str(fresh_run.id)


def _make_article(*, title: str, age_days: int, now: datetime) -> ArticleRecord:
    ts = now - timedelta(days=age_days)
    url = f"https://example.com/articles/{age_days}-{uuid4()}"
    return ArticleRecord(
        id=uuid4(),
        source_id=None,
        source_type="rss",
        source_name="OpenAI News",
        canonical_url=url,
        url_hash=compute_url_hash(url),
        simhash=compute_simhash(title),
        title=title,
        raw_content="Body",
        summary="Tóm tắt.",
        long_summary=None,
        tags=("ai",),
        importance_score=7,
        signal_heat_count=1,
        related_sources_json=(),
        metadata_json={},
        published_at=ts,
        fetched_at=ts,
    )


@pytest.mark.asyncio
async def test_retention_purge_keeps_179_days_and_deletes_181_days_with_structured_log() -> None:
    class _ListHandler(logging.Handler):
        def __init__(self) -> None:
            super().__init__()
            self.messages: list[str] = []

        def emit(self, record: logging.LogRecord) -> None:
            self.messages.append(self.format(record))

    repo = InMemoryNewsRepository()
    now = datetime.now(UTC)
    art_179 = _make_article(title="Retained 179d", age_days=179, now=now)
    art_180 = _make_article(
        title="Retained Boundary 180d",
        age_days=180,
        now=now + timedelta(seconds=5),
    )
    art_181 = _make_article(title="Expired 181d", age_days=181, now=now)
    for art in (art_179, art_180, art_181):
        repo.articles[art.id] = art

    app = create_app(
        settings=make_test_settings(news_retention_days=180),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={},
        news_curator=_StaticCurator(),
    )

    handler = _ListHandler()
    service_logger = logging.getLogger("omnibrief.news.service")
    service_logger.addHandler(handler)
    try:
        async with app.router.lifespan_context(app):
            actor = ActorContext(
                user_id=DEFAULT_TEST_OWNER_ID,
                email="owner@omnibrief.local",
                auth_mode="cookie",
            )
            deleted = await app.state.container.news_service.purge_expired_articles(
                actor=actor,
                now=now,
            )
            assert deleted == 1
            assert art_179.id in repo.articles
            assert art_180.id in repo.articles
            assert art_181.id not in repo.articles

            purge_logs = [
                json.loads(msg)
                for msg in handler.messages
                if "news_retention_purge_completed" in msg
            ]
            assert len(purge_logs) >= 1
            assert purge_logs[-1]["deleted_count"] == 1
            assert purge_logs[-1]["retention_days"] == 180
    finally:
        service_logger.removeHandler(handler)


@pytest.mark.asyncio
async def test_sync_executes_180_day_retention_purge_automatically() -> None:
    repo = InMemoryNewsRepository()
    now = datetime.now(UTC)
    kept = _make_article(title="Kept 179d", age_days=179, now=now)
    expired = _make_article(title="Expired 181d", age_days=181, now=now)
    repo.articles[kept.id] = kept
    repo.articles[expired.id] = expired

    app = create_app(
        settings=make_test_settings(news_retention_days=180),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={},
        news_curator=_StaticCurator(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            sync_resp = await cli.post("/api/v1/news/sync")
            assert sync_resp.status_code == 200

            kept_resp = await cli.get(f"/api/v1/news/articles/{kept.id}")
            assert kept_resp.status_code == 200
            expired_resp = await cli.get(f"/api/v1/news/articles/{expired.id}")
            assert expired_resp.status_code == 404
