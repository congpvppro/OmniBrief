"""End-to-end verification scenario for Tickets 1-3 (LlamaIndex RAG, Groq tools, LangSmith)."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from agent.config import AgentSettings  # noqa: E402
from agent.contracts.actor import AgentActor  # noqa: E402
from agent.contracts.rag import RagFilters  # noqa: E402
from agent.models.embedding import OpenAICompatibleEmbeddingAdapter  # noqa: E402
from agent.models.llm import create_chat_model  # noqa: E402
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer  # noqa: E402
from agent.rag.index import InMemoryChunkStore, RagIndexer  # noqa: E402
from agent.rag.ingestion import (  # noqa: E402
    build_email_document,
    build_job_document,
    build_news_document,
)
from agent.rag.query_engine import OmniBriefQueryEngine  # noqa: E402
from agent.rag.retriever import HybridRagRetriever  # noqa: E402
from agent.tools.mcp.registry import McpToolAdapter, NullMcpClient  # noqa: E402
from agent.tools.rag.llamaindex_tool import (  # noqa: E402
    RagSearchOutput,
    build_rag_search_tool,
    to_openai_tool_schema,
)


async def run_verification() -> int:
    settings = AgentSettings()
    actor = AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(settings=settings, sink=sink)
    embedder = OpenAICompatibleEmbeddingAdapter(settings=settings)
    store = InMemoryChunkStore()
    indexer = RagIndexer(
        chunk_store=store,
        embedding_port=embedder,
        chunk_size=180,
        chunk_overlap=24,
    )
    engine = OmniBriefQueryEngine(
        retriever=HybridRagRetriever(chunk_store=store, embedding_port=embedder),
        tracer=tracer,
        max_top_k=settings.max_rag_top_k,
    )

    # --- Seed realistic multi-domain fixtures ---
    news_id = uuid4()
    job_remote_id = uuid4()
    job_onsite_id = uuid4()
    email_id = uuid4()

    news_doc = build_news_document(
        owner_id=actor.user_id,
        article_id=news_id,
        title="Lab Benchmark Summary 2026",
        canonical_url="https://ai.example.com/deepseek-r3",
        summary="Tóm tắt mô hình mới dùng Mixture of Experts.",
        raw_content=(
            "DeepSeek R3 introduces a sparsely activated Mixture of Experts routing design "
            "with shared experts, cutting active inference compute per token by 70 percent."
        ),
        source_name="AI Lab Blog",
        source_type="rss",
        tags=("moe", "llm"),
        published_at=datetime(2026, 12, 13, 8, 0, tzinfo=UTC),
    )
    remote_job_doc = build_job_document(
        owner_id=actor.user_id,
        posting_id=job_remote_id,
        title="Senior AI Agent Engineer",
        company="OmniAI Labs",
        apply_url="https://jobs.example.com/omniai-agent",
        description_clean=(
            "Design LangGraph StateGraph workflows, LlamaIndex RAG pipelines over pgvector, "
            "and Python Pydantic tools. Remote APAC timezone."
        ),
        work_mode="remote",
        role_category="ai_ml",
        seniority="senior",
        status="new",
        is_expired=False,
        skills=("python", "langgraph", "llamaindex", "pgvector"),
        posted_at=datetime(2026, 12, 13, 9, 0, tzinfo=UTC),
    )
    onsite_job_doc = build_job_document(
        owner_id=actor.user_id,
        posting_id=job_onsite_id,
        title="Onsite Java Settlement Engineer",
        company="LocalBank",
        apply_url="https://jobs.example.com/localbank-java",
        description_clean="Maintain legacy core banking ledgers onsite in Ho Chi Minh City.",
        work_mode="onsite",
        role_category="backend",
        seniority="mid",
        status="new",
        is_expired=False,
        skills=("java",),
        posted_at=datetime(2026, 12, 13, 9, 0, tzinfo=UTC),
    )
    email_doc = build_email_document(
        owner_id=actor.user_id,
        email_id=email_id,
        thread_id="thread-verify-1",
        from_name="Minh Recruiter",
        from_email="recruiter@partner.ai",
        subject="Technical Screen Invitation",
        body_clean=(
            "Hi Owner, thanks for sharing your work.\n\n"
            "Action required: please confirm your interview slot before 2026-12-20 17:00 ICT."
        ),
        tray="needs_reply",
        topic="career",
        received_at=datetime(2026, 12, 13, 10, 0, tzinfo=UTC),
    )
    spam_doc = build_email_document(
        owner_id=actor.user_id,
        email_id=uuid4(),
        thread_id="thread-spam-1",
        from_name="Promo",
        from_email="promo@spam.invalid",
        subject="Buy now",
        body_clean="Discount offer",
        tray="spam",
        received_at=datetime(2026, 12, 13, 10, 0, tzinfo=UTC),
    )
    assert email_doc is not None
    assert spam_doc is None

    print("==> Indexing News, Jobs, and Email fixtures...")
    for doc in (news_doc, remote_job_doc, onsite_job_doc, email_doc):
        sync_res = await indexer.upsert_document(doc)
        print(
            f"  indexed domain={sync_res.domain} "
            f"status={sync_res.status} chunks={sync_res.chunk_count}"
        )

    idempotent_res = await indexer.upsert_document(news_doc)
    assert idempotent_res.status in {"skipped_unchanged", "degraded_keyword_only"}
    print(f"  re-index idempotency check: {idempotent_res.status}")

    # --- Ticket 1: Paraphrased News semantic query ---
    news_res = await engine.query(
        actor=actor,
        query="Which AI architecture uses sparse MoE routing to reduce inference cost?",
        filters=RagFilters(domains=("news",)),
        top_k=3,
    )
    assert not news_res.rag_empty and news_res.evidence[0].source_id == news_id
    print(
        f"==> [Ticket 1 PASS] News paraphrase query mode={news_res.retrieval_mode} "
        f"hit={news_res.evidence[0].title}"
    )

    # --- Ticket 2: Jobs WorkMode filter & Email deep-body deadline + TRACE-03 redaction ---
    jobs_res = await engine.query(
        actor=actor,
        query="LangGraph LlamaIndex pgvector",
        filters=RagFilters(domains=("jobs",), work_mode="remote"),
        top_k=3,
    )
    assert [e.source_id for e in jobs_res.evidence] == [job_remote_id]
    print(f"==> [Ticket 2a PASS] Jobs remote filter hit={jobs_res.evidence[0].title}")

    email_res = await engine.query(
        actor=actor,
        query="confirm interview deadline 2026-12-20",
        filters=RagFilters(domains=("email",), sender="recruiter@partner.ai"),
        top_k=3,
    )
    assert not email_res.rag_empty and "2026-12-20 17:00" in email_res.evidence[0].excerpt
    email_trace = [ev for ev in sink.events if "email" in str(ev.inputs)][-1]
    assert "2026-12-20 17:00" not in repr(email_trace)
    assert "recruiter@partner.ai" not in repr(email_trace)
    print("==> [Ticket 2b PASS] Email deep-body deadline retrieved & TRACE-03 trace redacted")

    # --- Ticket 3: rag_search_knowledge + MCP seam + Live Groq tool calling ---
    rag_tool = build_rag_search_tool(
        query_engine=engine,
        actor=actor,
        tracer=tracer,
        max_top_k=settings.max_rag_top_k,
    )
    mcp_adapter = McpToolAdapter(client=NullMcpClient(), tracer=tracer)
    mcp_tools = await mcp_adapter.build_tools(actor=actor)
    assert mcp_tools == []

    empty_raw = await rag_tool.ainvoke(
        {"query": "quantum teleportation patent 2099", "domains": ["news"]}
    )
    empty_out = RagSearchOutput.model_validate_json(empty_raw)
    assert empty_out.rag_empty is True and empty_out.status == "empty"
    print("==> [Ticket 3a PASS] rag_search_knowledge empty lookup returns rag_empty=True")

    chat_model = create_chat_model(settings)
    if chat_model.is_configured:
        schema = to_openai_tool_schema(rag_tool)
        llm_reply = await chat_model.complete(
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are OmniBrief Assistant. Use `rag_search_knowledge` to search "
                        "the indexed knowledge base before answering."
                    ),
                },
                {
                    "role": "user",
                    "content": "Find my remote AI Agent Engineer job posting using LangGraph.",
                },
            ],
            tools=[schema],
            temperature=0.0,
        )
        assert llm_reply.tool_calls, f"Expected Groq to call tool, got text={llm_reply.content!r}"
        first_call = llm_reply.tool_calls[0]
        assert first_call.name == "rag_search_knowledge"
        tool_json = await rag_tool.ainvoke(first_call.arguments)
        parsed = RagSearchOutput.model_validate_json(tool_json)
        assert not parsed.rag_empty
        print(
            f"==> [Ticket 3b PASS] Live Groq ({llm_reply.model}, {llm_reply.latency_ms}ms) "
            f"invoked `{first_call.name}` with args={json.dumps(first_call.arguments)} "
            f"-> hits={len(parsed.evidence)}, top_title={parsed.evidence[0].title!r}"
        )
    else:
        print("==> [Ticket 3b SKIP] LLM_API_KEY not configured in .env")

    print("\n==> LangSmith Trace Summary:")
    print(
        f"  project={tracer.project} cloud_export_enabled={tracer.is_cloud_export_enabled} "
        f"captured_spans={len(sink.events)}"
    )
    for ev in sink.events:
        print(
            f"  - span={ev.name} run_type={ev.run_type} status={ev.outputs.get('status')} "
            f"hit_count={ev.outputs.get('hit_count', len(ev.outputs.get('evidence', [])))}"
        )
    if not tracer.is_cloud_export_enabled:
        print(
            "  [NOTE] LANGSMITH_TRACING=true and LANGSMITH_API_KEY are not set in `.env`; "
            "traces were verified via InMemoryTraceSink with TRACE-03 redaction."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_verification()))
