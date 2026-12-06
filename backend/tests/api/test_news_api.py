"""HTTP API and facade tests for RSS ingestion, Stage 1 dedup, curation, and Daily Brief."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import OperationalError, ProgrammingError

from app.core.actor import ActorContext
from app.core.errors import LlmNotConfiguredError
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
from app.modules.news.public import NewsPublicFacade
from app.modules.news.repository import SqlNewsRepository
from app.modules.news.service import NewsService
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_llm_settings,
    make_test_settings,
)


class FakeRssFetcher:
    """Deterministic fetcher returning scripted candidates per source."""

    def __init__(self, candidates: list[FetchedCandidate]) -> None:
        self._candidates = candidates

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        return [c for c in self._candidates if c.source_id == source.id][:max_candidates]


class RecordingFakeCurator:
    """Deterministic curator recording calls to verify Stage 1 dedup skips LLM calls."""

    def __init__(self, mapping: dict[str, CurationResult], error: Exception | None = None) -> None:
        self.calls: list[str] = []
        self._mapping = mapping
        self._error = error

    async def curate(self, candidate: CurationInput) -> CurationResult:
        if self._error is not None:
            raise self._error
        self.calls.append(candidate.title)
        return self._mapping[candidate.title]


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
async def test_news_routes_require_owner_auth() -> None:
    repo = InMemoryNewsRepository()
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={"rss": FakeRssFetcher([])},
        news_curator=RecordingFakeCurator({}),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            for method, path in (
                ("POST", "/api/v1/news/sync"),
                ("GET", "/api/v1/news/sync/latest"),
                ("GET", "/api/v1/news/brief"),
                ("GET", "/api/v1/news/brief/dates"),
                ("GET", f"/api/v1/news/articles/{uuid4()}"),
            ):
                resp = await cli.request(method, path)
                assert resp.status_code == 401
                assert resp.headers["content-type"].startswith("application/problem+json")
                assert resp.json()["code"] == "AUTH_REQUIRED"


@pytest.mark.asyncio
async def test_sync_deduplicates_before_llm_curates_and_serves_ranked_daily_brief() -> None:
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
    now = datetime.now(UTC)
    high_body = (
        "OpenAI introduced an efficient reasoning transformer with adaptive compute kernels "
        "improving software engineering evaluation scores by twenty percent across repos."
    )
    near_dup_body = (
        "OpenAI introduced an efficient reasoning transformer with adaptive compute kernels, "
        "improving software engineering evaluation scores by twenty percent across repos!"
    )

    candidates = [
        _make_candidate(
            source=source,
            title="Adaptive Compute Reasoning Model",
            url="https://openai.com/index/adaptive-reasoning?utm_source=rss",
            body=high_body,
            published_at=now,
        ),
        _make_candidate(
            source=source,
            title="Adaptive Compute Reasoning Model (Exact URL Dup)",
            url="https://openai.com/index/adaptive-reasoning/",
            body="Completely different text but same canonical URL.",
            published_at=now,
        ),
        _make_candidate(
            source=source,
            title="Adaptive Compute Reasoning Model",
            url="https://mirror.example.com/adaptive-reasoning-mirror",
            body=near_dup_body,
            published_at=now,
        ),
        _make_candidate(
            source=source,
            title="Stale Old Post",
            url="https://openai.com/index/stale-old",
            body="Old article body outside 72-hour freshness window.",
            published_at=now - timedelta(hours=90),
        ),
        _make_candidate(
            source=source,
            title="Off-Topic Cooking Recipe",
            url="https://openai.com/index/pasta",
            body="How to boil pasta al dente with sea salt.",
            published_at=now,
        ),
        _make_candidate(
            source=source,
            title="Lightweight Tooling SDK Update",
            url="https://openai.com/index/sdk-minor",
            body="Minor SDK typing fix and release notes for streaming tool calls.",
            published_at=now - timedelta(hours=30),
        ),
    ]

    curator = RecordingFakeCurator(
        {
            "Adaptive Compute Reasoning Model": CurationResult(
                is_ai_related=True,
                importance_score=9,
                tags=("reasoning", "transformers"),
                summary="OpenAI ra mắt mô hình suy luận mới tối ưu hiệu năng kỹ thuật.",
                long_summary="- Tối ưu adaptive compute.\n- Tăng 20% điểm chuẩn code.",
            ),
            "Off-Topic Cooking Recipe": CurationResult(
                is_ai_related=False,
                importance_score=0,
                tags=(),
                summary="Không liên quan AI.",
                long_summary=None,
            ),
            "Lightweight Tooling SDK Update": CurationResult(
                is_ai_related=True,
                importance_score=5,
                tags=("sdk",),
                summary="Bản cập nhật SDK nhỏ hỗ trợ typing tốt hơn.",
                long_summary=None,
            ),
        }
    )

    repo = InMemoryNewsRepository([source])
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(api_key=None),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={"rss": FakeRssFetcher(candidates)},
        news_curator=curator,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            before_sync = await cli.get("/api/v1/news/sync/latest")
            assert before_sync.status_code == 200
            assert before_sync.json() == {"run": None}

            sync_resp = await cli.post("/api/v1/news/sync")
            assert sync_resp.status_code == 200
            run_data = sync_resp.json()["run"]
            assert run_data["status"] == "completed"
            assert run_data["fetched_count"] == 6
            assert run_data["deduplicated_count"] == 2
            assert run_data["curated_count"] == 2
            assert run_data["dropped_count"] == 2
            assert run_data["failed_count"] == 0

            # Crucial Stage 1 invariant: LLM was NOT called for the 2 duplicates or 1 stale item.
            assert curator.calls == [
                "Adaptive Compute Reasoning Model",
                "Off-Topic Cooking Recipe",
                "Lightweight Tooling SDK Update",
            ]

            brief_resp = await cli.get("/api/v1/news/brief")
            assert brief_resp.status_code == 200
            brief = brief_resp.json()
            assert brief["total"] == 2
            assert [a["title"] for a in brief["articles"]] == [
                "Adaptive Compute Reasoning Model",
                "Lightweight Tooling SDK Update",
            ]
            assert brief["articles"][0]["importance_score"] == 9
            assert brief["articles"][0]["summary"].startswith("OpenAI")

            article_id = brief["articles"][0]["id"]
            detail_resp = await cli.get(f"/api/v1/news/articles/{article_id}")
            assert detail_resp.status_code == 200
            assert detail_resp.json()["long_summary"] is not None
            assert detail_resp.json()["raw_content"] == high_body

            missing_resp = await cli.get(f"/api/v1/news/articles/{uuid4()}")
            assert missing_resp.status_code == 404
            assert missing_resp.headers["content-type"].startswith("application/problem+json")
            assert missing_resp.json()["code"] == "ARTICLE_NOT_FOUND"

            # Verify NewsPublicFacade contract (`search_news`, `get_article_detail`, etc.)
            facade = NewsPublicFacade(app.state.container.news_service)
            actor = ActorContext(
                user_id=DEFAULT_TEST_OWNER_ID,
                email="owner@omnibrief.local",
                auth_mode="cookie",
            )
            found = await facade.search_news(actor=actor, query="adaptive", limit=5)
            assert len(found) == 1
            assert found[0].canonical_url == "https://openai.com/index/adaptive-reasoning"
            detail_dto = await facade.get_article_detail(actor=actor, article_id=UUID(article_id))
            assert detail_dto is not None
            assert detail_dto.long_summary is not None
            assert await facade.list_trending_repos(actor=actor, limit=5) == []


@pytest.mark.asyncio
async def test_sync_returns_503_when_llm_key_missing_and_seeding_is_idempotent() -> None:
    repo = InMemoryNewsRepository()
    inserted_first = await repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES)
    inserted_second = await repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES)
    assert inserted_first == len(DEFAULT_AI_RSS_SOURCES)
    assert inserted_second == 0

    source = (await repo.list_enabled_sources())[0]
    candidate = _make_candidate(
        source=source,
        title="Fresh Post",
        url="https://openai.com/index/fresh",
        body="Body text requiring curation.",
        published_at=datetime.now(UTC),
    )

    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={"rss": FakeRssFetcher([candidate])},
        news_curator=RecordingFakeCurator(
            {},
            error=LlmNotConfiguredError("LLM_API_KEY must be configured."),
        ),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            sync_resp = await cli.post("/api/v1/news/sync")
            assert sync_resp.status_code == 503
            assert sync_resp.headers["content-type"].startswith("application/problem+json")
            assert sync_resp.json()["code"] == "LLM_NOT_CONFIGURED"

            latest_resp = await cli.get("/api/v1/news/sync/latest")
            assert latest_resp.status_code == 200
            assert latest_resp.json()["run"]["status"] == "failed"

    # Keep static reference check happy
    assert NewsService is not None


class _RefusingSessionFactory:
    def __call__(self) -> object:
        return self

    async def __aenter__(self) -> object:
        raise ConnectionRefusedError("postgresql://user:supersecret@127.0.0.1:5432/omnibrief")

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None


@pytest.mark.asyncio
async def test_news_endpoints_return_503_database_unavailable_when_postgres_refuses() -> None:
    sql_repo = SqlNewsRepository(_RefusingSessionFactory())  # type: ignore[arg-type]
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=sql_repo,
        news_fetchers={"rss": FakeRssFetcher([])},
        news_curator=RecordingFakeCurator({}),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            for method, path in (
                ("GET", "/api/v1/news/brief"),
                ("GET", "/api/v1/news/sync/latest"),
                ("POST", "/api/v1/news/sync"),
            ):
                resp = await cli.request(method, path)
                assert resp.status_code == 503
                assert resp.headers["content-type"].startswith("application/problem+json")
                body = resp.json()
                assert body["code"] == "DATABASE_UNAVAILABLE"
                assert body["trace_id"] == resp.headers["X-Trace-Id"]
                assert "database" in body["detail"].lower()
                assert "supersecret" not in resp.text


@pytest.mark.asyncio
async def test_sqlalchemy_errors_map_to_503_problem_details_without_leaking_dsn() -> None:
    class _RaisingRepo(InMemoryNewsRepository):
        def __init__(self, exc: Exception) -> None:
            super().__init__()
            self._exc = exc

        async def list_articles_for_window(
            self,
            *,
            start_utc: object,
            end_utc: object,
            limit: int,
            offset: int,
            source_type: str | None = None,
            category: str | None = None,
            source_id: UUID | None = None,
            tag: str | None = None,
            query: str | None = None,
        ) -> tuple[list[ArticleRecord], int]:
            _ = (start_utc, end_utc, limit, offset, source_type, category, source_id, tag, query)
            raise self._exc

    missing_table_app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=_RaisingRepo(
            ProgrammingError("SELECT 1", {}, Exception("relation sources does not exist"))
        ),
        news_fetchers={},
        news_curator=RecordingFakeCurator({}),
    )
    operational_app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=_RaisingRepo(
            OperationalError("SELECT 1", {}, Exception("postgresql://u:secretpass@db/app"))
        ),
        news_fetchers={},
        news_curator=RecordingFakeCurator({}),
    )

    async with missing_table_app.router.lifespan_context(missing_table_app):
        async with AsyncClient(
            transport=ASGITransport(app=missing_table_app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            resp = await cli.get("/api/v1/news/brief")
            assert resp.status_code == 503
            assert resp.json()["code"] == "DATABASE_UNAVAILABLE"
            assert "alembic upgrade head" in resp.json()["detail"].lower()

    async with operational_app.router.lifespan_context(operational_app):
        async with AsyncClient(
            transport=ASGITransport(app=operational_app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            resp = await cli.get("/api/v1/news/brief")
            assert resp.status_code == 503
            assert resp.json()["code"] == "DATABASE_UNAVAILABLE"
            assert "secretpass" not in resp.text


@pytest.mark.asyncio
async def test_brief_dates_timezone_bucketing_and_validation() -> None:
    src = SourceRecord(
        id=uuid4(),
        name="OpenAI News",
        source_type="rss",
        url="https://openai.com/news/rss.xml",
        category="AI Labs",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )
    repo = InMemoryNewsRepository([src])
    # 2026-12-02T20:00:00Z is 2026-12-03 03:00 in Asia/Ho_Chi_Minh (UTC+7),
    # and 2026-12-02 15:00 in America/New_York (UTC-5).
    art_boundary = ArticleRecord(
        id=uuid4(),
        source_id=src.id,
        source_type="rss",
        source_name=src.name,
        canonical_url="https://openai.com/news/boundary",
        url_hash=compute_url_hash("https://openai.com/news/boundary"),
        simhash=101,
        title="Midnight Boundary Reasoning",
        raw_content="Body",
        summary="Tóm tắt bài viết.",
        long_summary=None,
        tags=("reasoning",),
        importance_score=8,
        signal_heat_count=1,
        related_sources_json=(),
        metadata_json={},
        published_at=datetime(2026, 12, 2, 20, 0, tzinfo=UTC),
        fetched_at=datetime(2026, 12, 2, 20, 5, tzinfo=UTC),
    )
    art_earlier = ArticleRecord(
        id=uuid4(),
        source_id=src.id,
        source_type="rss",
        source_name=src.name,
        canonical_url="https://openai.com/news/earlier",
        url_hash=compute_url_hash("https://openai.com/news/earlier"),
        simhash=202,
        title="Earlier Briefing",
        raw_content="Body 2",
        summary="Tóm tắt bài trước.",
        long_summary=None,
        tags=("agents",),
        importance_score=6,
        signal_heat_count=1,
        related_sources_json=(),
        metadata_json={},
        published_at=datetime(2026, 12, 2, 10, 0, tzinfo=UTC),
        fetched_at=datetime(2026, 12, 2, 10, 5, tzinfo=UTC),
    )
    repo.articles[art_boundary.id] = art_boundary
    repo.articles[art_earlier.id] = art_earlier

    app = create_app(
        settings=make_test_settings(timezone="Asia/Ho_Chi_Minh"),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={},
        news_curator=RecordingFakeCurator({}),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            vn_resp = await cli.get("/api/v1/news/brief/dates")
            assert vn_resp.status_code == 200
            assert vn_resp.json() == {
                "timezone": "Asia/Ho_Chi_Minh",
                "dates": [
                    {"date": "2026-12-03", "count": 1},
                    {"date": "2026-12-02", "count": 1},
                ],
            }

            ny_resp = await cli.get("/api/v1/news/brief/dates", params={"tz": "America/New_York"})
            assert ny_resp.status_code == 200
            assert ny_resp.json() == {
                "timezone": "America/New_York",
                "dates": [{"date": "2026-12-02", "count": 2}],
            }

            for bad_tz in ("Invalid/Zone", "../../etc/passwd", ""):
                bad_resp = await cli.get("/api/v1/news/brief/dates", params={"tz": bad_tz})
                assert bad_resp.status_code == 422
                assert bad_resp.headers["content-type"].startswith("application/problem+json")


@pytest.mark.asyncio
async def test_brief_filters_bounds_and_article_detail_sanitization() -> None:
    src_labs = SourceRecord(
        id=uuid4(),
        name="OpenAI News",
        source_type="rss",
        url="https://openai.com/news/rss.xml",
        category="AI Labs",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )
    src_eng = SourceRecord(
        id=uuid4(),
        name="Simon Willison's Weblog",
        source_type="rss",
        url="https://simonwillison.net/atom/everything/",
        category="Engineering Blogs",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )
    src_hf = SourceRecord(
        id=uuid4(),
        name="Hugging Face Daily Papers",
        source_type="hf_papers",
        url="https://huggingface.co/papers",
        category="AI Research",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )
    repo = InMemoryNewsRepository([src_labs, src_eng, src_hf])

    now = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    a1 = ArticleRecord(
        id=uuid4(),
        source_id=src_labs.id,
        source_type="rss",
        source_name=src_labs.name,
        canonical_url="https://openai.com/news/sparse-100",
        url_hash=compute_url_hash("https://openai.com/news/sparse-100"),
        simhash=111,
        title="Sparse Attention 100% Speedup",
        raw_content="<script>alert('xss')</script><p>Paragraph one.</p><p>Paragraph two.</p>",
        summary="Tăng tốc 100% cơ chế attention thưa cho mô hình lớn.",
        long_summary="- Giảm bộ nhớ GPU.\n- Tăng tốc suy luận.",
        tags=("attention", "llm"),
        importance_score=9,
        signal_heat_count=2,
        related_sources_json=(
            {"source_name": "AI Media", "canonical_url": "https://media.example/a1"},
        ),
        metadata_json={},
        published_at=now,
        fetched_at=now,
    )
    a2 = ArticleRecord(
        id=uuid4(),
        source_id=src_eng.id,
        source_type="rss",
        source_name=src_eng.name,
        canonical_url="https://simonwillison.net/evals",
        url_hash=compute_url_hash("https://simonwillison.net/evals"),
        simhash=222,
        title="Tool Calling Evals Guide",
        raw_content="Plain text body for evals guide.",
        summary="Kinh nghiệm kiểm thử tool calling ổn định.",
        long_summary=None,
        tags=("evals", "agents"),
        importance_score=7,
        signal_heat_count=1,
        related_sources_json=(),
        metadata_json={},
        published_at=now - timedelta(hours=1),
        fetched_at=now,
    )
    a3 = ArticleRecord(
        id=uuid4(),
        source_id=src_hf.id,
        source_type="hf_papers",
        source_name=src_hf.name,
        canonical_url="https://huggingface.co/papers/2612.0001",
        url_hash=compute_url_hash("https://huggingface.co/papers/2612.0001"),
        simhash=333,
        title="Verifiable Reasoning Paper",
        raw_content="Paper abstract text.",
        summary="Bài báo về suy luận kiểm chứng được.",
        long_summary="- Đạt SOTA trên tập toán.",
        tags=("reasoning", "paper"),
        importance_score=8,
        signal_heat_count=1,
        related_sources_json=(),
        metadata_json={},
        published_at=now - timedelta(days=2),
        fetched_at=now,
    )
    for art in (a1, a2, a3):
        repo.articles[art.id] = art

    app = create_app(
        settings=make_test_settings(timezone="Asia/Ho_Chi_Minh"),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={},
        news_curator=RecordingFakeCurator({}),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            # Filter by date
            date_resp = await cli.get("/api/v1/news/brief", params={"date": "2026-12-03"})
            assert date_resp.status_code == 200
            date_json = date_resp.json()
            assert date_json["total"] == 2
            assert [item["title"] for item in date_json["articles"]] == [
                "Sparse Attention 100% Speedup",
                "Tool Calling Evals Guide",
            ]
            assert set(date_json["facets"]["categories"]) == {"AI Labs", "Engineering Blogs"}
            assert set(date_json["facets"]["tags"]) == {"attention", "llm", "evals", "agents"}

            # Filter by category while keeping facets for the window
            cat_resp = await cli.get(
                "/api/v1/news/brief",
                params={"date": "2026-12-03", "category": "Engineering Blogs"},
            )
            assert cat_resp.status_code == 200
            assert cat_resp.json()["total"] == 1
            assert cat_resp.json()["articles"][0]["id"] == str(a2.id)
            assert set(cat_resp.json()["facets"]["categories"]) == {"AI Labs", "Engineering Blogs"}

            # Filter by source_type
            hf_resp = await cli.get(
                "/api/v1/news/brief",
                params={"date": "2026-12-01", "source_type": "hf_papers"},
            )
            assert hf_resp.status_code == 200
            assert hf_resp.json()["total"] == 1
            assert hf_resp.json()["articles"][0]["id"] == str(a3.id)

            # Filter by source_id
            src_resp = await cli.get(
                "/api/v1/news/brief",
                params={"date": "2026-12-03", "source_id": str(src_labs.id)},
            )
            assert src_resp.status_code == 200
            assert [item["id"] for item in src_resp.json()["articles"]] == [str(a1.id)]

            # Filter by tag (case-insensitive)
            tag_resp = await cli.get(
                "/api/v1/news/brief",
                params={"date": "2026-12-03", "tag": "LLM"},
            )
            assert tag_resp.status_code == 200
            assert [item["id"] for item in tag_resp.json()["articles"]] == [str(a1.id)]

            # Keyword search `q` with literal `%` and pagination bounds
            q_resp = await cli.get(
                "/api/v1/news/brief",
                params={"date": "2026-12-03", "q": "100%"},
            )
            assert q_resp.status_code == 200
            assert [item["id"] for item in q_resp.json()["articles"]] == [str(a1.id)]

            # Query bounds enforcement
            too_long_q = await cli.get(
                "/api/v1/news/brief",
                params={"q": "x" * 201},
            )
            assert too_long_q.status_code == 422
            assert too_long_q.json()["code"] == "VALIDATION_ERROR"

            too_big_limit = await cli.get(
                "/api/v1/news/brief",
                params={"limit": 101},
            )
            assert too_big_limit.status_code == 422

            bad_source_type = await cli.get(
                "/api/v1/news/brief",
                params={"source_type": "unknown_type"},
            )
            assert bad_source_type.status_code == 422

            # Detail endpoint sanitizes residual HTML/XSS while preserving paragraphs & Signal Heat
            detail_resp = await cli.get(f"/api/v1/news/articles/{a1.id}")
            assert detail_resp.status_code == 200
            detail = detail_resp.json()
            assert "<script" not in detail["raw_content"]
            assert "alert" not in detail["raw_content"]
            assert detail["raw_content"] == "Paragraph one.\n\nParagraph two."
            assert detail["signal_heat_count"] == 2
            assert detail["related_sources"] == [
                {
                    "source_name": "AI Media",
                    "canonical_url": "https://media.example/a1",
                    "source_type": None,
                    "title": None,
                }
            ]


@pytest.mark.asyncio
async def test_brief_other_category_includes_orphaned_articles_from_deleted_sources() -> None:
    src_labs = SourceRecord(
        id=uuid4(),
        name="OpenAI News",
        source_type="rss",
        url="https://openai.com/news/rss.xml",
        category="AI Labs",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )
    repo = InMemoryNewsRepository([src_labs])
    now = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)

    active_article = ArticleRecord(
        id=uuid4(),
        source_id=src_labs.id,
        source_type="rss",
        source_name=src_labs.name,
        canonical_url="https://openai.com/news/active-source",
        url_hash=compute_url_hash("https://openai.com/news/active-source"),
        simhash=101,
        title="Active Source Article",
        raw_content="Body active",
        summary="Tóm tắt bài còn nguồn.",
        long_summary=None,
        tags=("llm",),
        importance_score=8,
        signal_heat_count=1,
        related_sources_json=(),
        metadata_json={},
        published_at=now,
        fetched_at=now,
    )
    orphaned_article = ArticleRecord(
        id=uuid4(),
        source_id=None,
        source_type="rss",
        source_name="Deleted Custom Feed",
        canonical_url="https://deleted.example.com/orphaned-post",
        url_hash=compute_url_hash("https://deleted.example.com/orphaned-post"),
        simhash=202,
        title="Orphaned Deleted-Source Article",
        raw_content="Body orphaned",
        summary="Tóm tắt bài từ nguồn đã xóa.",
        long_summary=None,
        tags=("custom",),
        importance_score=7,
        signal_heat_count=1,
        related_sources_json=(),
        metadata_json={},
        published_at=now - timedelta(minutes=10),
        fetched_at=now,
    )
    repo.articles[active_article.id] = active_article
    repo.articles[orphaned_article.id] = orphaned_article

    app = create_app(
        settings=make_test_settings(timezone="Asia/Ho_Chi_Minh"),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=repo,
        news_fetchers={},
        news_curator=RecordingFakeCurator({}),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            all_resp = await cli.get("/api/v1/news/brief", params={"date": "2026-12-03"})
            assert all_resp.status_code == 200
            assert set(all_resp.json()["facets"]["categories"]) == {"AI Labs", "Other"}

            other_resp = await cli.get(
                "/api/v1/news/brief",
                params={"date": "2026-12-03", "category": "Other"},
            )
            assert other_resp.status_code == 200
            assert other_resp.json()["total"] == 1
            assert other_resp.json()["articles"][0]["id"] == str(orphaned_article.id)
