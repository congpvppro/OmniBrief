"""TDD tests for Tickets 4 & 5: Unified LangGraph StateGraph, CRAG, Privacy & Checkpoints."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver

from agent.config import AgentSettings
from agent.contracts.actor import AgentActor
from agent.contracts.rag import ChatModelResponse, ToolCallRequest
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer
from agent.rag.index import InMemoryChunkStore, RagIndexer
from agent.rag.ingestion import build_email_document, build_news_document
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort
from agent.tests.test_wave1_tools_and_crag import (
    _FakeEmailReadPort,
    _FakeJobsPort,
    _FakeNewsPort,
    _FakeWebSearchPort,
)
from agent.workflows.graph import AssistantRuntime


def _make_actor() -> AgentActor:
    return AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )


class _ScriptedChatModel:
    """Deterministic tool-calling LLM fake driven by a scripted sequence of responses."""

    def __init__(self, responses: list[ChatModelResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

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
        self.calls.append(
            {
                "messages": list(messages),
                "tool_names": [t["function"]["name"] for t in (tools or []) if isinstance(t, dict)],
                "temperature": temperature,
            }
        )
        if not self._responses:
            return ChatModelResponse(content="Thiếu dữ liệu.", model="fake-groq")
        return self._responses.pop(0)


def _build_runtime(
    *,
    chat_model: _ScriptedChatModel,
    store: InMemoryChunkStore | None = None,
    jobs_port: _FakeJobsPort | None = None,
    web_port: _FakeWebSearchPort | None = None,
    checkpointer: MemorySaver | None = None,
    sink: InMemoryTraceSink | None = None,
) -> AssistantRuntime:
    active_store = store or InMemoryChunkStore()
    embedder = FakeSemanticEmbeddingPort()
    active_sink = sink or InMemoryTraceSink()
    tracer = LangSmithTracer(sink=active_sink)
    engine = OmniBriefQueryEngine(
        chunk_store=active_store,
        embedding_port=embedder,
        tracer=tracer,
    )
    return AssistantRuntime(
        settings=AgentSettings(_env_file=None, allow_cloud_for_email=True),
        chat_model=chat_model,
        query_engine=engine,
        news_port=_FakeNewsPort(uuid4()),
        email_port=_FakeEmailReadPort(uuid4()),
        jobs_port=jobs_port or _FakeJobsPort(uuid4()),
        web_search_port=web_port or _FakeWebSearchPort(),
        tracer=tracer,
        checkpointer=checkpointer or MemorySaver(),
    )


async def test_graph_ambiguous_prompt_routes_to_clarification() -> None:
    actor = _make_actor()
    model = _ScriptedChatModel([])
    runtime = _build_runtime(chat_model=model)

    result = await runtime.invoke_turn(
        actor=actor,
        session_id="sess-clarify",
        user_message="giúp tôi",
    )
    assert "clarification_node" in result.route_trace
    assert result.evidence == []
    assert "AI News" in result.answer or "Jobs" in result.answer
    assert model.calls == []


async def test_graph_crag_public_empty_rag_triggers_rewrite_then_tavily_fallback() -> None:
    actor = _make_actor()
    web_port = _FakeWebSearchPort()
    model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="c1",
                        name="rag_search_knowledge",
                        arguments={"query": "Groq Llama4 hardware 2026", "domains": ["news"]},
                    ),
                ),
            ),
            ChatModelResponse(
                content=(
                    "Theo nguồn web công khai mới nhất, đã có công bố mô hình mới "
                    "(https://tavily-source.example.com/ai-update)."
                ),
                model="fake-groq",
            ),
        ]
    )
    runtime = _build_runtime(chat_model=model, web_port=web_port)

    events = [
        ev
        async for ev in runtime.astream_turn(
            actor=actor,
            session_id="sess-tavily",
            user_message="Tin AI mới nhất về Groq Llama4 hardware 2026 là gì?",
        )
    ]
    done = [ev for ev in events if ev.kind == "done"][-1].data
    assert "tavily_fallback" in done["route_trace"]
    assert any(
        tc["name"] == "rag_search_knowledge" and "rewritten_query" in str(tc.get("output") or "")
        for tc in done["tool_call_details"]
    )
    assert len(web_port.calls) == 1
    assert any(
        ev.get("canonical_url") == "https://tavily-source.example.com/ai-update"
        for ev in done["evidence"]
    )


async def test_graph_private_email_empty_rag_blocks_tavily_strictly() -> None:
    actor = _make_actor()
    web_port = _FakeWebSearchPort()
    sink = InMemoryTraceSink()
    model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="c1",
                        name="rag_search_knowledge",
                        arguments={"query": "email bí mật không tồn tại", "domains": ["email"]},
                    ),
                ),
            ),
            ChatModelResponse(
                content="Thiếu dữ liệu: không tìm thấy email nào khớp yêu cầu trong hộp thư.",
                model="fake-groq",
            ),
        ]
    )
    runtime = _build_runtime(chat_model=model, web_port=web_port, sink=sink)

    result = await runtime.invoke_turn(
        actor=actor,
        session_id="sess-private",
        user_message="Kiểm tra email bí mật không tồn tại về hợp đồng của tôi",
    )
    assert "tavily_fallback" not in result.route_trace
    assert web_port.calls == []
    # Ensure tavily_web_search was NEVER even bound to the LLM tools list on private query
    assert "tavily_web_search" not in model.calls[0]["tool_names"]
    assert "Thiếu dữ liệu" in result.answer


async def test_graph_reflection_retries_unsupported_claim_once_and_persists_checkpoint() -> None:
    actor = _make_actor()
    store = InMemoryChunkStore()
    embedder = FakeSemanticEmbeddingPort()
    indexer = RagIndexer(chunk_store=store, embedding_port=embedder)
    news_doc = build_news_document(
        owner_id=actor.user_id,
        article_id=uuid4(),
        title="Sparse MoE Release",
        canonical_url="https://ai.example.com/moe",
        summary="MoE saves compute.",
        raw_content="Sparse Mixture of Experts routing cuts inference compute.",
        source_name="Lab",
        source_type="rss",
        published_at=datetime(2026, 12, 13, 8, 0, tzinfo=UTC),
    )
    await indexer.upsert_document(news_doc)

    shared_saver = MemorySaver()

    # Turn 1: model first emits unsupported claim with zero evidence -> reflection triggers 1 retry
    model_t1 = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="Công ty ABC đã đạt 99.9% doanh thu $500M năm 2026.",
                model="fake-groq",
            ),
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="c2",
                        name="rag_search_knowledge",
                        arguments={"query": "Mixture of Experts routing", "domains": ["news"]},
                    ),
                ),
            ),
            ChatModelResponse(
                content="Sparse Mixture of Experts routing giúp giảm chi phí suy luận.",
                model="fake-groq",
            ),
        ]
    )
    rt1 = _build_runtime(chat_model=model_t1, store=store, checkpointer=shared_saver)
    res1 = await rt1.invoke_turn(
        actor=actor,
        session_id="sess-persist",
        user_message="Tin Sparse MoE Release nói gì?",
    )
    assert "reflection_node" in res1.route_trace
    assert "Sparse Mixture of Experts" in res1.answer
    assert len(res1.evidence) >= 1

    # Turn 2 on a brand-new runtime instance sharing the same checkpointer restores history
    model_t2 = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="Như đã trao đổi ở lượt trước, MoE giúp giảm compute.",
                model="fake-groq",
            )
        ]
    )
    rt2 = _build_runtime(chat_model=model_t2, store=store, checkpointer=shared_saver)
    res2 = await rt2.invoke_turn(
        actor=actor,
        session_id="sess-persist",
        user_message="Tóm tắt ngắn lại ý vừa rồi về MoE",
    )
    assert "MoE" in res2.answer
    # Verify restored Turn 1 conversation history was passed into Turn 2's messages
    history_blob = json.dumps(model_t2.calls[0]["messages"], ensure_ascii=False)
    assert "Tin Sparse MoE Release" in history_blob


async def test_graph_email_evidence_and_redacted_langsmith_span() -> None:
    actor = _make_actor()
    store = InMemoryChunkStore()
    embedder = FakeSemanticEmbeddingPort()
    indexer = RagIndexer(chunk_store=store, embedding_port=embedder)
    email_doc = build_email_document(
        owner_id=actor.user_id,
        email_id=uuid4(),
        thread_id="t-1",
        from_name="HR",
        from_email="hr@company.ai",
        subject="Interview",
        body_clean="Please confirm your interview slot before 2026-12-20.",
        tray="needs_reply",
        received_at=datetime(2026, 12, 14, 8, 0, tzinfo=UTC),
    )
    assert email_doc is not None
    await indexer.upsert_document(email_doc)

    sink = InMemoryTraceSink()
    model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="c_email",
                        name="rag_search_knowledge",
                        arguments={"query": "2026-12-20 interview", "domains": ["email"]},
                    ),
                ),
            ),
            ChatModelResponse(
                content="Hạn xác nhận phỏng vấn là trước 2026-12-20.",
                model="fake-groq",
            ),
        ]
    )
    runtime = _build_runtime(chat_model=model, store=store, sink=sink)
    res = await runtime.invoke_turn(
        actor=actor,
        session_id="sess-email-1",
        user_message="Email phỏng vấn yêu cầu xác nhận trước ngày nào?",
    )
    assert "2026-12-20" in res.answer
    assert any(ev["domain"] == "email" for ev in res.evidence)
    assert "2026-12-20" not in repr(sink.events)


async def test_graph_jobs_search_chains_to_get_job_detail_in_single_turn() -> None:
    actor = _make_actor()
    job_id = uuid4()
    model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="c_search",
                        name="search_jobs",
                        arguments={"query": "AI", "work_mode": "remote"},
                    ),
                ),
            ),
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="c_detail",
                        name="get_job_detail",
                        arguments={"posting_id": str(job_id)},
                    ),
                ),
            ),
            ChatModelResponse(
                content=(
                    "Vị trí AI Agent Engineer tại OmniLabs (Remote) yêu cầu: "
                    "Build LangGraph + LlamaIndex systems."
                ),
                model="fake-groq",
            ),
        ]
    )
    runtime = _build_runtime(chat_model=model, jobs_port=_FakeJobsPort(job_id))

    result = await runtime.invoke_turn(
        actor=actor,
        session_id="sess-jobs-chain",
        user_message="Xem chi tiết yêu cầu của vị trí AI Engineer remote",
    )
    assert result.route_trace.count("tools_node") == 2
    system_prompt = model.calls[0]["messages"][0]["content"]
    assert "get_job_detail" in system_prompt
    assert any(
        ev.get("domain") == "jobs"
        and ev.get("source_id") == str(job_id)
        and "Build LangGraph + LlamaIndex systems." in str(ev.get("excerpt", ""))
        for ev in result.evidence
    )
    assert "Build LangGraph + LlamaIndex systems." in result.answer


async def test_graph_partial_rag_allows_tavily_fallback_and_single_rewrite() -> None:
    actor = _make_actor()
    store = InMemoryChunkStore()
    embedder = FakeSemanticEmbeddingPort()
    indexer = RagIndexer(chunk_store=store, embedding_port=embedder)
    article_id = uuid4()
    news_doc = build_news_document(
        owner_id=actor.user_id,
        article_id=article_id,
        title="OpenAI GPT-5 release",
        canonical_url="https://ai.example.com/openai-gpt5",
        summary="OpenAI GPT-5 release highlights.",
        raw_content="OpenAI GPT-5 release brings stronger reasoning benchmarks.",
        source_name="Lab",
        source_type="rss",
        published_at=datetime(2026, 12, 13, 8, 0, tzinfo=UTC),
    )
    await indexer.upsert_document(news_doc)

    web_port = _FakeWebSearchPort()
    model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="c_rag",
                        name="rag_search_knowledge",
                        arguments={"query": "OpenAI GPT-5 release", "domains": ["news"]},
                    ),
                ),
            ),
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="c_web_1",
                        name="tavily_web_search",
                        arguments={"query": "Anthropic Claude update"},
                    ),
                ),
            ),
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="c_web_2",
                        name="tavily_web_search",
                        arguments={"query": "Anthropic Claude 4 benchmark 2026"},
                    ),
                ),
            ),
            ChatModelResponse(
                content=(
                    "Nguồn nội bộ có OpenAI GPT-5 release; nguồn web bổ sung cập nhật "
                    "từ https://tavily-source.example.com/ai-update."
                ),
                model="fake-groq",
            ),
        ]
    )
    runtime = _build_runtime(chat_model=model, store=store, web_port=web_port)

    result = await runtime.invoke_turn(
        actor=actor,
        session_id="sess-partial-public",
        user_message="So sánh tin mới nhất về OpenAI GPT-5 và Anthropic Claude",
    )
    assert "empty or insufficient" in model.calls[0]["messages"][0]["content"]
    assert "tavily_fallback" not in result.route_trace
    assert len(web_port.calls) == 2
    assert "tavily_web_search" not in model.calls[3]["tool_names"]
    assert any(ev.get("source_id") == str(article_id) for ev in result.evidence)
    assert any(
        ev.get("canonical_url") == "https://tavily-source.example.com/ai-update"
        for ev in result.evidence
    )
