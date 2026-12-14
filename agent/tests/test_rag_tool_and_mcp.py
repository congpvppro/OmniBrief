"""TDD tests for Ticket 3: `rag_search_knowledge` LangGraph tool and MCP seam."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain_core.tools import StructuredTool
from pydantic import ValidationError

from agent.contracts.actor import AgentActor
from agent.contracts.mcp import McpToolSpec
from agent.contracts.rag import (
    ChatModelResponse,
    EvidenceReference,
    ToolCallRequest,
)
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer
from agent.rag.index import InMemoryChunkStore, RagIndexer
from agent.rag.ingestion import build_email_document, build_job_document, build_news_document
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.rag.retriever import HybridRagRetriever
from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort
from agent.tools.mcp.registry import McpToolAdapter, NullMcpClient
from agent.tools.rag.llamaindex_tool import (
    RagSearchInput,
    RagSearchOutput,
    build_rag_search_tool,
    to_openai_tool_schema,
)


def _make_actor() -> AgentActor:
    return AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )


class _StubLifecyclePort:
    """Simulates backend live check rejecting purged sources or stale content hashes."""

    def __init__(self, valid_versions: dict[UUID, str]) -> None:
        self._valid_versions = valid_versions

    async def filter_valid_evidence(
        self,
        *,
        owner_id: UUID,
        candidates: Sequence[EvidenceReference],
    ) -> list[EvidenceReference]:
        _ = owner_id
        return [
            item
            for item in candidates
            if self._valid_versions.get(item.source_id) == item.content_hash
        ]


async def test_rag_search_knowledge_tool_filters_lifecycle_budget_and_errors() -> None:
    actor = _make_actor()
    store = InMemoryChunkStore()
    embedder = FakeSemanticEmbeddingPort()
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(sink=sink)
    indexer = RagIndexer(
        chunk_store=store,
        embedding_port=embedder,
        chunk_size=120,
        chunk_overlap=16,
    )

    old_news_id = uuid4()
    new_news_id = uuid4()
    purged_news_id = uuid4()
    job_remote_id = uuid4()
    email_id = uuid4()

    old_news = build_news_document(
        owner_id=actor.user_id,
        article_id=old_news_id,
        title="Old AI Release",
        canonical_url="https://news.example.com/old",
        summary="Old release",
        raw_content="Sparse Mixture of Experts architecture in Q1.",
        source_name="Blog",
        source_type="rss",
        published_at=datetime(2026, 11, 1, 8, 0, tzinfo=UTC),
    )
    new_news = build_news_document(
        owner_id=actor.user_id,
        article_id=new_news_id,
        title="Recent AI Release",
        canonical_url="https://news.example.com/new",
        summary="New release",
        raw_content="Sparse Mixture of Experts routing benchmarks released in December.",
        source_name="Blog",
        source_type="rss",
        published_at=datetime(2026, 12, 13, 8, 0, tzinfo=UTC),
    )
    purged_news = build_news_document(
        owner_id=actor.user_id,
        article_id=purged_news_id,
        title="Purged AI Release",
        canonical_url="https://news.example.com/purged",
        summary="Purged",
        raw_content="Sparse Mixture of Experts draft retracted after publication.",
        source_name="Blog",
        source_type="rss",
        published_at=datetime(2026, 12, 13, 9, 0, tzinfo=UTC),
    )
    job_doc = build_job_document(
        owner_id=actor.user_id,
        posting_id=job_remote_id,
        title="Agent Platform Engineer",
        company="OmniAI",
        apply_url="https://jobs.example.com/remote-agent",
        description_clean="Remote APAC role building LangGraph tools and LlamaIndex retrievers.",
        work_mode="remote",
        status="new",
        is_expired=False,
        posted_at=datetime(2026, 12, 13, 10, 0, tzinfo=UTC),
    )
    email_doc = build_email_document(
        owner_id=actor.user_id,
        email_id=email_id,
        thread_id="t-tool-1",
        from_name="HR Team",
        from_email="hr@omniai.dev",
        subject="Technical Screen Confirmation",
        body_clean="Confirm your availability for system design before 2026-12-22.",
        tray="needs_reply",
        received_at=datetime(2026, 12, 13, 11, 0, tzinfo=UTC),
    )
    assert email_doc is not None

    for doc in (old_news, new_news, purged_news, job_doc, email_doc):
        await indexer.upsert_document(doc)

    # Purged source omitted from live lifecycle registry; old/new/job/email carry valid content_hash
    lifecycle = _StubLifecyclePort(
        {
            old_news_id: old_news.content_hash,
            new_news_id: new_news.content_hash,
            job_remote_id: job_doc.content_hash,
            email_id: email_doc.content_hash,
        }
    )
    engine = OmniBriefQueryEngine(
        retriever=HybridRagRetriever(chunk_store=store, embedding_port=embedder),
        lifecycle_port=lifecycle,
        tracer=tracer,
        max_top_k=5,
    )

    tool = build_rag_search_tool(
        query_engine=engine,
        actor=actor,
        tracer=tracer,
        max_top_k=4,
    )
    assert isinstance(tool, StructuredTool)
    assert tool.name == "rag_search_knowledge"

    # 1. News date filter excludes Nov article AND lifecycle filter drops purged article
    raw_news = await tool.ainvoke(
        {
            "query": "Mixture of Experts routing benchmarks",
            "domains": ["news"],
            "date_from": "2026-12-01T00:00:00Z",
            "top_k": 10,  # clamped to max_top_k=4
        }
    )
    parsed_news = RagSearchOutput.model_validate_json(raw_news)
    assert parsed_news.status == "ok"
    assert parsed_news.rag_empty is False
    assert [ev.source_id for ev in parsed_news.evidence] == [str(new_news_id)]

    # 2. Jobs work_mode filter
    raw_jobs = await tool.ainvoke(
        {
            "query": "LangGraph LlamaIndex",
            "domains": ["jobs"],
            "work_mode": "remote",
            "top_k": 3,
        }
    )
    parsed_jobs = RagSearchOutput.model_validate_json(raw_jobs)
    assert parsed_jobs.status == "ok"
    assert [ev.source_id for ev in parsed_jobs.evidence] == [str(job_remote_id)]

    # 3. Email sender filter
    raw_email = await tool.ainvoke(
        {
            "query": "2026-12-22 system design",
            "domains": ["email"],
            "sender": "hr@omniai.dev",
            "top_k": 3,
        }
    )
    parsed_email = RagSearchOutput.model_validate_json(raw_email)
    assert parsed_email.status == "ok"
    assert [ev.source_id for ev in parsed_email.evidence] == [str(email_id)]
    assert "2026-12-22" in parsed_email.evidence[0].excerpt

    # 4. Empty retrieval sets rag_empty=True for CRAG fallback
    raw_empty = await tool.ainvoke(
        {
            "query": "nonexistent quantum hardware release",
            "domains": ["jobs"],
            "work_mode": "onsite",
        }
    )
    parsed_empty = RagSearchOutput.model_validate_json(raw_empty)
    assert parsed_empty.status == "empty"
    assert parsed_empty.rag_empty is True
    assert parsed_empty.evidence == []

    # 5. Invalid actor rejected at tool boundary
    bad_actor = AgentActor(
        user_id=UUID("00000000-0000-0000-0000-000000000000"),
        email="",
    )
    bad_tool = build_rag_search_tool(query_engine=engine, actor=bad_actor, tracer=tracer)
    parsed_unauth = RagSearchOutput.model_validate_json(
        await bad_tool.ainvoke({"query": "anything", "domains": ["news"]})
    )
    assert parsed_unauth.status == "unauthorized"
    assert parsed_unauth.rag_empty is True

    # 6. Upstream query error returns sanitized status="error" without raw secret/stack text
    class _FailingQueryEngine:
        async def query(self, **kwargs: Any) -> Any:
            _ = kwargs
            raise RuntimeError("INTERNAL_DB_SECRET_LEAK connection failed")

    err_tool = build_rag_search_tool(
        query_engine=_FailingQueryEngine(),  # type: ignore[arg-type]
        actor=actor,
        tracer=tracer,
    )
    parsed_err = RagSearchOutput.model_validate_json(
        await err_tool.ainvoke({"query": "news today", "domains": ["news"]})
    )
    assert parsed_err.status == "error"
    assert parsed_err.rag_empty is True
    assert "INTERNAL_DB_SECRET_LEAK" not in (parsed_err.error_message or "")


async def test_rag_tool_end_to_end_model_invocation_and_trace_redaction() -> None:
    actor = _make_actor()
    store = InMemoryChunkStore()
    embedder = FakeSemanticEmbeddingPort()
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(sink=sink)
    indexer = RagIndexer(chunk_store=store, embedding_port=embedder)

    email_id = uuid4()
    doc = build_email_document(
        owner_id=actor.user_id,
        email_id=email_id,
        thread_id="t-model-1",
        from_name="Talent Partner",
        from_email="talent@deepmind.example",
        subject="Interview Take-home",
        body_clean="Submit architecture write-up before 2026-12-25.",
        tray="needs_reply",
        received_at=datetime(2026, 12, 13, 12, 0, tzinfo=UTC),
    )
    assert doc is not None
    await indexer.upsert_document(doc)

    engine = OmniBriefQueryEngine(
        retriever=HybridRagRetriever(chunk_store=store, embedding_port=embedder),
        tracer=tracer,
    )
    tool = build_rag_search_tool(query_engine=engine, actor=actor, tracer=tracer)
    schema = to_openai_tool_schema(tool)
    assert schema["type"] == "function"
    assert schema["function"]["name"] == "rag_search_knowledge"

    class _FakeToolCallingModel:
        @property
        def is_configured(self) -> bool:
            return True

        async def complete(
            self,
            *,
            messages: Sequence[dict[str, Any]],
            tools: Sequence[dict[str, Any]] | None = None,
            temperature: float = 0.1,
        ) -> ChatModelResponse:
            _ = (messages, tools, temperature)
            return ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="call_rag_1",
                        name="rag_search_knowledge",
                        arguments={
                            "query": "architecture write-up 2026-12-25",
                            "domains": ["email"],
                            "sender": "talent@deepmind.example",
                        },
                    ),
                ),
            )

    model = _FakeToolCallingModel()
    reply = await model.complete(
        messages=[{"role": "user", "content": "When is my DeepMind take-home due?"}],
        tools=[schema],
    )
    assert len(reply.tool_calls) == 1
    call = reply.tool_calls[0]
    raw_result = await tool.ainvoke(call.arguments)
    out = RagSearchOutput.model_validate_json(raw_result)
    assert out.status == "ok"
    assert "2026-12-25" in out.evidence[0].excerpt

    # Tool span emitted to LangSmith sink with private email excerpt redacted
    tool_events = [ev for ev in sink.events if ev.name == "tool.rag_search_knowledge"]
    assert len(tool_events) == 1
    assert "2026-12-25" not in repr(tool_events[0])


async def test_mcp_tool_adapter_seam_enforces_actor_allowlist_and_risk() -> None:
    actor = _make_actor()
    null_client = NullMcpClient()
    assert await null_client.list_tools() == []

    recorded_calls: list[dict[str, Any]] = []

    class _FakeMcpClient:
        async def list_tools(self) -> list[McpToolSpec]:
            return [
                McpToolSpec(
                    server_name="github",
                    tool_name="get_repo_readme",
                    description="Fetch public GitHub repository README",
                    risk_level="read",
                ),
                McpToolSpec(
                    server_name="github",
                    tool_name="delete_repo",
                    description="Dangerous delete operation",
                    risk_level="high_impact",
                ),
            ]

        async def call_tool(
            self,
            *,
            owner_id: UUID,
            server_name: str,
            tool_name: str,
            arguments: dict[str, Any],
        ) -> dict[str, Any]:
            recorded_calls.append(
                {
                    "owner_id": owner_id,
                    "server_name": server_name,
                    "tool_name": tool_name,
                    "arguments": arguments,
                }
            )
            return {"ok": True, "readme": "Agentic RAG repository overview"}

    sink = InMemoryTraceSink()
    adapter = McpToolAdapter(client=_FakeMcpClient(), tracer=LangSmithTracer(sink=sink))
    tools = await adapter.build_tools(
        actor=actor,
        allowed_tools={("github", "get_repo_readme")},
    )
    assert len(tools) == 1
    assert tools[0].name == "mcp__github__get_repo_readme"
    assert (tools[0].metadata or {}).get("risk_level") == "read"

    output = await tools[0].ainvoke({"payload": {"repo": "Echo-tl/my_agentic_rag"}})
    assert "Agentic RAG repository overview" in output
    assert len(recorded_calls) == 1
    assert recorded_calls[0]["owner_id"] == actor.user_id
    assert len(sink.events) == 1


async def test_tool_extra_forbid_and_mcp_default_deny_schema_and_timeout() -> None:
    actor = _make_actor()

    with pytest.raises(ValidationError):
        RagSearchInput.model_validate({"query": "hello", "unexpected_field": 123})

    class _SlowAndStrictMcpClient:
        async def list_tools(self) -> list[McpToolSpec]:
            return [
                McpToolSpec(
                    server_name="fs",
                    tool_name="read_doc",
                    description="Read document with strict schema",
                    input_schema={
                        "type": "object",
                        "properties": {"path": {"type": "string"}},
                        "required": ["path"],
                        "additionalProperties": False,
                    },
                    risk_level="read",
                ),
                McpToolSpec(
                    server_name="fs",
                    tool_name="hang_doc",
                    description="Slow MCP call",
                    risk_level="read",
                ),
            ]

        async def call_tool(
            self,
            *,
            owner_id: UUID,
            server_name: str,
            tool_name: str,
            arguments: dict[str, Any],
        ) -> dict[str, Any]:
            _ = (owner_id, server_name, arguments)
            if tool_name == "hang_doc":
                await asyncio.sleep(0.5)
            return {"ok": True}

    adapter = McpToolAdapter(
        client=_SlowAndStrictMcpClient(),
        tracer=LangSmithTracer(sink=InMemoryTraceSink()),
        timeout_seconds=0.05,
    )

    # Default-deny when allowed_tools is omitted or empty
    assert await adapter.build_tools(actor=actor, allowed_tools=None) == []
    assert await adapter.build_tools(actor=actor, allowed_tools=set()) == []

    tools = await adapter.build_tools(
        actor=actor,
        allowed_tools={("fs", "read_doc"), ("fs", "hang_doc")},
    )
    assert len(tools) == 2

    read_tool = tools[0]
    missing_req = json.loads(await read_tool.ainvoke({"payload": {}}))
    assert missing_req["ok"] is False
    assert "Missing required" in missing_req["error"]

    extra_prop = json.loads(await read_tool.ainvoke({"payload": {"path": "a.md", "extra": "bad"}}))
    assert extra_prop["ok"] is False
    assert "Unexpected MCP argument" in extra_prop["error"]

    hang_tool = tools[1]
    timed_out = json.loads(await hang_tool.ainvoke({"payload": {}}))
    assert timed_out["ok"] is False
    assert "timed out" in timed_out["error"]
