"""Real PostgreSQL 16 integration tests for Job Scout tables, partial lock, and persistence."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.actor import ActorContext
from app.main import create_app
from app.modules.jobs.errors import JobPostingNotFoundError
from app.modules.jobs.models import JobSyncRunModel
from app.modules.jobs.ports import BoardFetchResult, JobWatchRecord, RawJobCandidate
from app.modules.jobs.public import JobsPublicFacade
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    make_test_email_settings,
    make_test_embedding_settings,
    make_test_gmail_oauth_settings,
    make_test_jev_settings,
    make_test_llm_settings,
    make_test_settings,
)

_TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "").strip()
_BACKEND_DIR = Path(__file__).resolve().parents[2]


def _normalize_asyncpg_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url


class _PgFakeJobBoardAdapter:
    def __init__(self, board_name: str, candidates: tuple[RawJobCandidate, ...]) -> None:
        self._board_name = board_name
        self._candidates = candidates

    @property
    def board_name(self) -> str:
        return self._board_name

    async def fetch(self, *, watch: JobWatchRecord, results_limit: int) -> BoardFetchResult:
        _ = (watch, results_limit)
        return BoardFetchResult(board=self._board_name, candidates=self._candidates)


@pytest.mark.skipif(
    not _TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL not set; requires PostgreSQL 16 + pgvector",
)
async def test_jobs_migrations_partial_index_onboarding_and_postings_postgres() -> None:
    async_url = _normalize_asyncpg_url(_TEST_DATABASE_URL)

    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", async_url)
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")

    engine = create_async_engine(async_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE job_postings, job_sync_runs, job_watches "
                    "RESTART IDENTITY CASCADE"
                )
            )
    finally:
        await engine.dispose()

    now = datetime.now(UTC)
    linkedin_adapter = _PgFakeJobBoardAdapter(
        "linkedin",
        (
            RawJobCandidate(
                board="linkedin",
                external_id="pg-li-1",
                apply_url="https://vn.linkedin.com/jobs/view/pg-ai-1",
                title="Senior AI Engineer",
                company="VNG Cloud",
                location_raw="TP.HCM",
                country="Vietnam",
                description_raw="<p>Build RAG systems. Lương 40 - 60 triệu.</p>",
                posted_at=now,
                source_tags=("PyTorch", "RAG"),
            ),
        ),
    )
    indeed_adapter = _PgFakeJobBoardAdapter(
        "indeed",
        (
            RawJobCandidate(
                board="indeed",
                external_id="pg-in-1",
                apply_url="https://vn.indeed.com/viewjob?jk=pg-in-1",
                title="Senior AI Engineer",
                company="VNG Cloud Corp",
                location_raw="Ho Chi Minh City",
                country="Vietnam",
                description_raw="<p>Full JD with FastAPI & PostgreSQL.</p>",
                posted_at=now,
                source_tags=("FastAPI",),
            ),
        ),
    )

    app = create_app(
        settings=make_test_settings(database_url=SecretStr(async_url)),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        job_adapters={"linkedin": linkedin_adapter, "indeed": indeed_adapter},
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

            onboard_resp = await cli.post(
                "/api/v1/jobs/watches/onboarding",
                json={
                    "roles": ["ai_ml"],
                    "work_modes": ["remote", "hybrid"],
                    "cities": ["Ho Chi Minh City"],
                    "include_starter_ats": False,
                    "background": False,
                },
            )
            assert onboard_resp.status_code == 200
            body = onboard_resp.json()
            assert body["sync"]["run"]["status"] == "completed"
            assert body["sync"]["run"]["inserted_count"] == 1
            assert body["sync"]["run"]["deduped_count"] == 1

            postings_resp = await cli.get("/api/v1/jobs/postings")
            assert postings_resp.status_code == 200
            postings_data = postings_resp.json()
            assert postings_data["total"] == 1
            assert len(postings_data["postings"][0]["seen_sources"]) == 2

            facets_resp = await cli.get("/api/v1/jobs/postings/facets")
            assert facets_resp.status_code == 200
            facets_data = facets_resp.json()
            assert facets_data["role_categories"] == [{"value": "ai_ml", "count": 1}]
            assert any(item["value"] == "PyTorch" for item in facets_data["top_skills"])

            watch_id = body["watches"][0]["id"]
            patch_watch = await cli.patch(
                f"/api/v1/jobs/watches/{watch_id}",
                json={"is_enabled": False},
            )
            assert patch_watch.status_code == 200
            assert patch_watch.json()["is_enabled"] is False
            del_watch = await cli.delete(f"/api/v1/jobs/watches/{watch_id}")
            assert del_watch.status_code == 204

            # Verify JobsPublicFacade read, bookmark, and cross-owner isolation on PostgreSQL.
            posting_id = postings_data["postings"][0]["id"]
            facade = JobsPublicFacade(app.state.container.jobs_service)
            owner_actor = ActorContext(
                user_id=DEFAULT_TEST_OWNER_ID,
                email="owner@omnibrief.local",
                auth_mode="cookie",
            )
            other_actor = ActorContext(
                user_id=uuid4(),
                email="other@omnibrief.local",
                auth_mode="cookie",
            )
            facade_hits = await facade.search_jobs(
                actor=owner_actor,
                query="RAG",
                role_category="ai_ml",
                limit=5,
            )
            assert len(facade_hits) == 1
            assert facade_hits[0].id == UUID(posting_id)
            assert await facade.search_jobs(actor=other_actor, query="RAG", limit=5) == []

            facade_detail = await facade.get_job_detail(
                actor=owner_actor, posting_id=UUID(posting_id)
            )
            assert facade_detail is not None
            assert len(facade_detail.seen_sources) == 2
            assert (
                await facade.get_job_detail(actor=other_actor, posting_id=UUID(posting_id)) is None
            )
            with pytest.raises(JobPostingNotFoundError):
                await facade.bookmark_job(actor=other_actor, posting_id=UUID(posting_id))

            bookmarked = await facade.bookmark_job(actor=owner_actor, posting_id=UUID(posting_id))
            assert bookmarked.status == "saved"

            # Verify Ticket 05 PostgreSQL deadline pruning, saved/applied protection,
            # include_expired filtering, and manual DELETE /postings/{posting_id}.
            save_resp = await cli.patch(
                f"/api/v1/jobs/postings/{posting_id}/status",
                json={"status": "saved"},
            )
            assert save_resp.status_code == 200

            db_manager = app.state.container.db_manager
            assert db_manager is not None
            async with db_manager.session_factory() as session:
                async with session.begin():
                    await session.execute(
                        text("UPDATE job_postings SET expires_at = :past_ts WHERE id = :pid"),
                        {
                            "past_ts": datetime.now(UTC) - timedelta(hours=1),
                            "pid": UUID(posting_id),
                        },
                    )

            linkedin_adapter._candidates = (
                RawJobCandidate(
                    board="linkedin",
                    external_id="pg-li-expired-new",
                    apply_url="https://vn.linkedin.com/jobs/view/pg-expired-new",
                    title="Expired New Posting",
                    company="Old Co",
                    posted_at=now - timedelta(days=2),
                    expires_at=now - timedelta(hours=2),
                ),
            )
            indeed_adapter._candidates = ()

            await cli.post(
                "/api/v1/jobs/watches",
                json={
                    "name": "Prune Check Watch",
                    "keywords": ["AI"],
                    "enabled_boards": ["linkedin"],
                },
            )
            prune_sync = await cli.post("/api/v1/jobs/sync", json={"background": False})
            assert prune_sync.status_code == 200
            assert prune_sync.json()["run"]["pruned_count"] == 2

            active_after_prune = (await cli.get("/api/v1/jobs/postings")).json()
            assert active_after_prune["total"] == 0

            saved_expired = (
                await cli.get(
                    "/api/v1/jobs/postings",
                    params={"status": "saved", "include_expired": "true"},
                )
            ).json()
            assert saved_expired["total"] == 1
            assert saved_expired["postings"][0]["is_expired"] is True

            del_posting = await cli.delete(f"/api/v1/jobs/postings/{posting_id}")
            assert del_posting.status_code == 204
            del_posting_missing = await cli.delete(f"/api/v1/jobs/postings/{posting_id}")
            assert del_posting_missing.status_code == 404

            # Verify partial unique index enforces at most one running job_sync_run per owner.
            async with db_manager.session_factory() as session:
                async with session.begin():
                    session.add(
                        JobSyncRunModel(
                            id=uuid4(),
                            owner_id=DEFAULT_TEST_OWNER_ID,
                            trigger_type="manual",
                            status="running",
                            boards_total=2,
                            boards_completed=0,
                            started_at=datetime.now(UTC),
                        )
                    )
            with pytest.raises(IntegrityError):
                async with db_manager.session_factory() as session:
                    async with session.begin():
                        session.add(
                            JobSyncRunModel(
                                id=uuid4(),
                                owner_id=DEFAULT_TEST_OWNER_ID,
                                trigger_type="manual",
                                status="running",
                                boards_total=2,
                                boards_completed=0,
                                started_at=datetime.now(UTC),
                            )
                        )
