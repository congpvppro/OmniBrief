"""Real PostgreSQL 16 + pgvector integration tests for Phase 4 RAG (`rag_chunks` migration)."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.ext.asyncio import create_async_engine

from agent.contracts.actor import AgentActor
from agent.contracts.rag import RagFilters
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer
from agent.rag.index import PostgresPgVectorChunkStore, RagIndexer
from agent.rag.ingestion import build_email_document, build_job_document, build_news_document
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.rag.retriever import HybridRagRetriever

_TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "").strip()
_BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"


def _normalize_asyncpg_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url


class _DeterministicPgVectorEmbedder:
    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail

    @property
    def is_configured(self) -> bool:
        return True

    @property
    def version(self) -> str:
        return "pg-test-embed:768"

    def _vec(self, text: str) -> list[float]:
        lowered = text.lower()
        vec = [0.0] * 768
        if any(k in lowered for k in ("mixture", "moe", "experts", "routing")):
            vec[0] = 1.0
        if any(k in lowered for k in ("langgraph", "remote", "agentic")):
            vec[1] = 1.0
        if any(k in lowered for k in ("interview", "deadline", "2026-12-20")):
            vec[2] = 1.0
        if sum(abs(v) for v in vec) == 0.0:
            vec[3] = 1.0
        return vec

    async def embed_text(self, text: str) -> list[float] | None:
        if self.should_fail:
            raise RuntimeError("Simulated outage")
        return self._vec(text)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        if self.should_fail:
            raise RuntimeError("Simulated outage")
        return [self._vec(t) for t in texts]


@pytest.mark.skipif(
    not _TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL not set; requires PostgreSQL 16 + pgvector",
)
async def test_postgres_pgvector_rag_lifecycle_across_all_three_corpora() -> None:
    async_url = _normalize_asyncpg_url(_TEST_DATABASE_URL)

    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", async_url)
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")

    engine = create_async_engine(async_url, pool_pre_ping=True)
    try:
        actor = AgentActor(
            user_id=uuid4(),
            email="pg-test-owner@omnibrief.local",
            auth_mode="dev_auto_login",
        )
        embedder = _DeterministicPgVectorEmbedder()
        store = PostgresPgVectorChunkStore(engine=engine)
        indexer = RagIndexer(
            chunk_store=store,
            embedding_port=embedder,
            chunk_size=120,
            chunk_overlap=20,
        )
        sink = InMemoryTraceSink()
        query_engine = OmniBriefQueryEngine(
            retriever=HybridRagRetriever(chunk_store=store, embedding_port=embedder),
            tracer=LangSmithTracer(sink=sink),
        )

        news_id = uuid4()
        old_news_id = uuid4()
        job_id = uuid4()
        expired_job_id = uuid4()
        email_id = uuid4()

        news_doc = build_news_document(
            owner_id=actor.user_id,
            article_id=news_id,
            title="Architecture Report 2026",
            canonical_url="https://news.example.com/moe-report",
            summary="Summary",
            raw_content="Sparse Mixture of Experts routing reduces active inference cost.",
            source_name="Lab Blog",
            source_type="rss",
            published_at=datetime(2026, 12, 12, 8, 0, tzinfo=UTC),
        )
        old_news_doc = build_news_document(
            owner_id=actor.user_id,
            article_id=old_news_id,
            title="Archive Report 2025",
            canonical_url="https://news.example.com/old-moe",
            summary="Old Summary",
            raw_content="Older Mixture of Experts baseline.",
            source_name="Lab Blog",
            source_type="rss",
            published_at=datetime(2026, 10, 1, 8, 0, tzinfo=UTC),
        )
        job_doc = build_job_document(
            owner_id=actor.user_id,
            posting_id=job_id,
            title="AI Engineer",
            company="RemoteCorp",
            apply_url="https://jobs.example.com/1",
            description_clean="Build LangGraph agentic systems from anywhere.",
            work_mode="remote",
            status="saved",
            is_expired=False,
            posted_at=datetime(2026, 12, 12, 9, 0, tzinfo=UTC),
        )
        expired_job_doc = build_job_document(
            owner_id=actor.user_id,
            posting_id=expired_job_id,
            title="Expired AI Engineer",
            company="OldCorp",
            apply_url="https://jobs.example.com/expired",
            description_clean="Expired LangGraph agentic posting.",
            work_mode="remote",
            status="saved",
            is_expired=True,
            posted_at=datetime(2026, 11, 1, 9, 0, tzinfo=UTC),
        )
        email_doc = build_email_document(
            owner_id=actor.user_id,
            email_id=email_id,
            thread_id="t-pg-1",
            from_name="Recruiter",
            from_email="talent@company.ai",
            subject="Schedule follow-up",
            body_clean=(
                "Introductory text.\n\nPlease confirm your interview slot before 2026-12-20."
            ),
            tray="needs_reply",
            received_at=datetime(2026, 12, 12, 10, 0, tzinfo=UTC),
        )
        assert email_doc is not None

        assert (await indexer.upsert_document(news_doc)).status == "indexed"
        assert (await indexer.upsert_document(news_doc)).status == "skipped_unchanged"
        assert (await indexer.upsert_document(old_news_doc)).status == "indexed"
        assert (await indexer.upsert_document(job_doc)).status == "indexed"
        assert (await indexer.upsert_document(expired_job_doc)).status == "indexed"
        assert (await indexer.upsert_document(email_doc)).status == "indexed"

        # Date-filtered News query excludes October article
        news_res = await query_engine.query(
            actor=actor,
            query="Which model uses MoE routing?",
            filters=RagFilters(
                domains=("news",),
                date_from=datetime(2026, 12, 1, 0, 0, tzinfo=UTC),
                date_to=datetime(2026, 12, 31, 23, 59, tzinfo=UTC),
            ),
        )
        assert [e.source_id for e in news_res.evidence] == [news_id]

        # Jobs filter matches work_mode + job_status and excludes is_expired=True by default
        job_res = await query_engine.query(
            actor=actor,
            query="LangGraph agentic",
            filters=RagFilters(domains=("jobs",), work_mode="remote", job_status="saved"),
        )
        assert [e.source_id for e in job_res.evidence] == [job_id]

        # Update replacement check
        updated_news = build_news_document(
            owner_id=actor.user_id,
            article_id=news_id,
            title="Architecture Report 2026",
            canonical_url="https://news.example.com/moe-report",
            summary="Updated",
            raw_content="Revised Mixture of Experts quantization notes.",
            source_name="Lab Blog",
            source_type="rss",
            published_at=datetime(2026, 12, 12, 8, 0, tzinfo=UTC),
        )
        assert (await indexer.upsert_document(updated_news)).status == "indexed"
        chunks = await store.list_source_chunks(
            owner_id=actor.user_id, domain="news", source_id=news_id
        )
        assert all(c.content_hash == updated_news.content_hash for c in chunks)

        email_res = await query_engine.query(
            actor=actor,
            query="interview deadline",
            filters=RagFilters(domains=("email",), sender="talent@company.ai"),
        )
        assert email_res.evidence and "2026-12-20" in email_res.evidence[0].excerpt

        # Keyword fallback when embedding errors
        embedder.should_fail = True
        kw_res = await query_engine.query(
            actor=actor,
            query="2026-12-20",
            filters=RagFilters(domains=("email",), sender="talent@company.ai"),
        )
        assert kw_res.status == "degraded_keyword_only"
        assert kw_res.retrieval_mode == "keyword"
        assert kw_res.evidence and kw_res.evidence[0].source_id == email_id
        embedder.should_fail = False

        # Cleanup isolation
        await indexer.prune_missing_sources(
            owner_id=actor.user_id, domain="news", active_source_ids=set()
        )
        await indexer.prune_missing_sources(
            owner_id=actor.user_id, domain="jobs", active_source_ids=set()
        )
        await indexer.prune_missing_sources(
            owner_id=actor.user_id, domain="email", active_source_ids=set()
        )
    finally:
        await engine.dispose()
