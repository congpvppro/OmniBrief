"""TDD tests for Ticket 2: Jobs and Email LlamaIndex RAG + TRACE-03 redaction."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from agent.contracts.actor import AgentActor
from agent.contracts.rag import RagFilters
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer
from agent.rag.index import InMemoryChunkStore, RagIndexer
from agent.rag.ingestion import build_email_document, build_job_document
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.rag.retriever import HybridRagRetriever
from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort


def _make_actor() -> AgentActor:
    return AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )


async def test_jobs_rag_filtering_status_change_and_deadline_pruning() -> None:
    actor = _make_actor()
    store = InMemoryChunkStore()
    embedder = FakeSemanticEmbeddingPort()
    indexer = RagIndexer(
        chunk_store=store,
        embedding_port=embedder,
        chunk_size=100,
        chunk_overlap=16,
    )
    engine = OmniBriefQueryEngine(
        retriever=HybridRagRetriever(chunk_store=store, embedding_port=embedder),
        tracer=LangSmithTracer(sink=InMemoryTraceSink()),
    )

    remote_job_id = uuid4()
    onsite_job_id = uuid4()
    expired_job_id = uuid4()

    remote_doc = build_job_document(
        owner_id=actor.user_id,
        posting_id=remote_job_id,
        title="Senior AI Engineer (LLM Agents)",
        company="Anthropic Partner Labs",
        apply_url="https://jobs.example.com/ai-remote",
        description_clean=(
            "Build production LangGraph and LlamaIndex agentic RAG pipelines with pgvector. "
            "Full remote flexibility across APAC timezones and strong Python typing."
        ),
        work_mode="remote",
        role_category="ai_ml",
        seniority="senior",
        status="new",
        is_expired=False,
        skills=("python", "langgraph", "llamaindex", "pgvector"),
        posted_at=datetime(2026, 12, 11, 10, 0, tzinfo=UTC),
    )
    onsite_doc = build_job_document(
        owner_id=actor.user_id,
        posting_id=onsite_job_id,
        title="Backend Python Engineer",
        company="Local FinTech",
        apply_url="https://jobs.example.com/be-onsite",
        description_clean=(
            "Develop high-throughput PostgreSQL microservices for payment settlement. "
            "Onsite attendance in District 1, Ho Chi Minh City required."
        ),
        work_mode="onsite",
        role_category="backend",
        seniority="mid",
        status="new",
        is_expired=False,
        skills=("python", "postgresql"),
        posted_at=datetime(2026, 12, 11, 10, 0, tzinfo=UTC),
    )
    expired_doc = build_job_document(
        owner_id=actor.user_id,
        posting_id=expired_job_id,
        title="Remote AI Research Engineer",
        company="Expired Lab",
        apply_url="https://jobs.example.com/expired",
        description_clean="LangGraph remote position whose application deadline already passed.",
        work_mode="remote",
        role_category="ai_ml",
        seniority="senior",
        status="saved",
        is_expired=True,
        skills=("langgraph",),
        posted_at=datetime(2026, 11, 1, 10, 0, tzinfo=UTC),
    )

    await indexer.upsert_document(remote_doc)
    await indexer.upsert_document(onsite_doc)
    await indexer.upsert_document(expired_doc)

    # Filter by work_mode="remote" excludes onsite AND expired by default
    remote_res = await engine.query(
        actor=actor,
        query="LangGraph LlamaIndex agentic RAG pgvector",
        filters=RagFilters(domains=("jobs",), work_mode="remote"),
        top_k=5,
    )
    assert remote_res.status == "ok"
    assert [hit.source_id for hit in remote_res.evidence] == [remote_job_id]

    # Updating status from "new" -> "saved" re-indexes and supports job_status filtering
    saved_doc = build_job_document(
        owner_id=actor.user_id,
        posting_id=remote_job_id,
        title="Senior AI Engineer (LLM Agents)",
        company="Anthropic Partner Labs",
        apply_url="https://jobs.example.com/ai-remote",
        description_clean=remote_doc.body.split("\n\n", 1)[-1],
        work_mode="remote",
        role_category="ai_ml",
        seniority="senior",
        status="saved",
        is_expired=False,
        skills=("python", "langgraph", "llamaindex", "pgvector"),
        posted_at=datetime(2026, 12, 11, 10, 0, tzinfo=UTC),
    )
    status_sync = await indexer.upsert_document(saved_doc)
    assert status_sync.status == "indexed"

    saved_res = await engine.query(
        actor=actor,
        query="LangGraph",
        filters=RagFilters(domains=("jobs",), work_mode="remote", job_status="saved"),
        top_k=5,
    )
    assert [hit.source_id for hit in saved_res.evidence] == [remote_job_id]

    # Deadline Pruning removes missing/hard-deleted postings
    pruned = await indexer.prune_missing_sources(
        owner_id=actor.user_id,
        domain="jobs",
        active_source_ids={remote_job_id},
    )
    assert pruned >= 2
    after_prune = await engine.query(
        actor=actor,
        query="PostgreSQL settlement",
        filters=RagFilters(domains=("jobs",), work_mode="onsite"),
        top_k=5,
    )
    assert after_prune.rag_empty is True


async def test_email_rag_sender_filter_deep_deadline_spam_skip_and_trace_redaction() -> None:
    actor = _make_actor()
    store = InMemoryChunkStore()
    embedder = FakeSemanticEmbeddingPort()
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(sink=sink)
    indexer = RagIndexer(
        chunk_store=store,
        embedding_port=embedder,
        chunk_size=75,
        chunk_overlap=15,
    )
    engine = OmniBriefQueryEngine(
        retriever=HybridRagRetriever(chunk_store=store, embedding_port=embedder),
        tracer=tracer,
    )

    # Spam and drafts are excluded from default Email RAG indexing
    assert (
        build_email_document(
            owner_id=actor.user_id,
            email_id=uuid4(),
            thread_id="thread-spam",
            from_name="Promo Bot",
            from_email="deals@spammer.invalid",
            subject="50% discount",
            body_clean="Buy crypto courses today",
            tray="spam",
            received_at=datetime(2026, 12, 12, 8, 0, tzinfo=UTC),
        )
        is None
    )
    assert (
        build_email_document(
            owner_id=actor.user_id,
            email_id=uuid4(),
            thread_id="thread-draft",
            from_name="Owner",
            from_email="owner@omnibrief.local",
            subject="Draft reply",
            body_clean="Unfinished draft body",
            tray="needs_reply",
            is_draft=True,
            received_at=datetime(2026, 12, 12, 8, 0, tzinfo=UTC),
        )
        is None
    )

    recruiter_email_id = uuid4()
    other_email_id = uuid4()

    # Reply deadline appears ONLY deep inside the third paragraph, NOT in subject
    deep_body = (
        "Thank you for applying to our Applied AI Systems team in Singapore and Ho Chi Minh City. "
        "The engineering panel reviewed your work on agent evaluation and RAG benchmarks. "
        "Next step: we would like to schedule a 45-minute technical architecture screen next week. "
        "Action required: please confirm your interview slot before 2026-12-20 17:00 ICT "
        "so our coordinator can lock the calendar invite."
    )
    recruiter_doc = build_email_document(
        owner_id=actor.user_id,
        email_id=recruiter_email_id,
        thread_id="thread-recruiter-01",
        from_name="Minh Recruiter",
        from_email="minh@anthropic-partner.example",
        subject="Next Steps — Applied AI Team",
        body_clean=deep_body,
        tray="needs_reply",
        topic="career",
        received_at=datetime(2026, 12, 12, 9, 0, tzinfo=UTC),
    )
    other_doc = build_email_document(
        owner_id=actor.user_id,
        email_id=other_email_id,
        thread_id="thread-school-02",
        from_name="Registrar Office",
        from_email="registrar@university.edu",
        subject="Semester Registration Update",
        body_clean="Course registration closes 2026-12-28 12:00 ICT.",
        tray="updates",
        topic="school",
        received_at=datetime(2026, 12, 12, 10, 0, tzinfo=UTC),
    )
    assert recruiter_doc is not None and other_doc is not None

    await indexer.upsert_document(recruiter_doc)
    await indexer.upsert_document(other_doc)

    res = await engine.query(
        actor=actor,
        query="interview slot confirm deadline 2026-12-20",
        filters=RagFilters(domains=("email",), sender="minh@anthropic-partner.example"),
        top_k=5,
    )
    assert res.status == "ok"
    assert len(res.evidence) >= 1
    assert all(hit.source_id == recruiter_email_id for hit in res.evidence)
    assert any("2026-12-20 17:00" in hit.excerpt for hit in res.evidence)

    # Verify TRACE-03 redaction: no email body, subject, or excerpt leaks to LangSmith trace
    assert len(sink.events) == 1
    trace_serialized = repr(sink.events[0])
    assert "2026-12-20 17:00" not in trace_serialized
    assert "minh@anthropic-partner.example" not in trace_serialized
    assert "Next Steps" not in trace_serialized
    assert "[REDACTED_PRIVATE]" in trace_serialized

    # Purging source removes chunks cleanly
    deleted = await indexer.delete_source(
        owner_id=actor.user_id, domain="email", source_id=recruiter_email_id
    )
    assert deleted >= 1
    after_purge = await engine.query(
        actor=actor,
        query="2026-12-20 17:00",
        filters=RagFilters(domains=("email",), sender="minh@anthropic-partner.example"),
        top_k=5,
    )
    assert after_purge.rag_empty is True
