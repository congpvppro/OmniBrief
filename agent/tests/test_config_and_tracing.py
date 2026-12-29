"""TDD tests for AgentSettings defaults and LangSmith TRACE-03 payload redaction."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr

from agent.config import AgentSettings
from agent.contracts.actor import AgentActor
from agent.contracts.rag import ChatModelResponse, ToolCallRequest
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer, redact_trace_payload
from agent.rag.index import InMemoryChunkStore
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.tests.test_assistant_graph import _ScriptedChatModel
from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort
from agent.tests.test_wave1_tools_and_crag import (
    _FakeEmailReadPort,
    _FakeJobsPort,
    _FakeNewsPort,
    _FakeWebSearchPort,
)
from agent.workflows.graph import AssistantRuntime


def test_agent_settings_defaults_and_privacy_flags() -> None:
    settings = AgentSettings(_env_file=None)

    assert settings.llm_base_url == "https://api.groq.com/openai/v1"
    assert settings.llm_model == "openai/gpt-oss-120b"
    assert settings.embedding_model == "gemini-embedding-001"
    assert settings.embedding_dimensions == 768
    assert settings.embedding_version == "gemini-embedding-001:768"
    assert settings.langsmith_tracing is False
    assert settings.langsmith_project == "omnibrief-agent"
    assert settings.allow_cloud_for_email is False
    assert settings.allow_cloud_for_cv is False
    assert settings.chunk_size == 512
    assert settings.chunk_overlap == 64
    assert settings.eval_max_workers == 2
    assert settings.eval_max_retries == 4
    assert settings.resolved_eval_llm_base_url == settings.llm_base_url
    assert settings.resolved_eval_llm_model == "openai/gpt-oss-120b"
    assert settings.resolved_eval_llm_api_key is None
    assert settings.resolved_eval_embedding_base_url == settings.embedding_base_url
    assert settings.resolved_eval_embedding_model == "gemini-embedding-001"
    assert settings.resolved_eval_embedding_api_key is None

    overridden = AgentSettings(
        _env_file=None,
        llm_api_key=SecretStr("runtime-key"),
        embedding_api_key=SecretStr("runtime-emb-key"),
        eval_llm_base_url="https://judge.example.com/v1",
        eval_llm_api_key=SecretStr("judge-key"),
        eval_llm_model="judge-model",
        eval_embedding_base_url="https://emb-judge.example.com/v1",
        eval_embedding_api_key=SecretStr("emb-judge-key"),
        eval_embedding_model="emb-judge-model",
        eval_max_workers=4,
        eval_max_retries=6,
    )
    assert overridden.resolved_eval_llm_base_url == "https://judge.example.com/v1"
    assert overridden.resolved_eval_llm_model == "judge-model"
    assert overridden.resolved_eval_llm_api_key is not None
    assert overridden.resolved_eval_llm_api_key.get_secret_value() == "judge-key"
    assert overridden.resolved_eval_embedding_base_url == "https://emb-judge.example.com/v1"
    assert overridden.resolved_eval_embedding_model == "emb-judge-model"
    assert overridden.resolved_eval_embedding_api_key is not None
    assert overridden.resolved_eval_embedding_api_key.get_secret_value() == "emb-judge-key"
    assert overridden.eval_max_workers == 4
    assert overridden.eval_max_retries == 6


def test_redact_trace_payload_masks_secrets_email_and_cv_fields() -> None:
    payload: dict[str, Any] = {
        "api_key": "gsk_super_secret_value_123456",
        "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "nested": {
            "raw_token": "lsv2_pt_secret_key_here",
            "tavily_key": "tvly-secret-999",
            "gemini": "AIzaSySecretKeyHere",
        },
        "domain": "email",
        "source_id": str(uuid4()),
        "from_email": "recruiter@anthropic.com",
        "from_name": "Jane Recruiter",
        "subject": "Confidential Interview Offer Salary 120M",
        "snippet": "Please confirm slot before Friday 17:00.",
        "body_clean": "Private interview details and compensation breakdown.",
        "excerpt": "Private email body excerpt that must never leave boundary.",
        "master_cv": "Nguyen Van A - Private CV Phone +84901234567",
        "tailored_cv": "Tailored CV Markdown content",
        "cv_content": "Sensitive CV text",
        "chunk_index": 2,
        "status": "ok",
        "rag_empty": False,
    }

    redacted = redact_trace_payload(payload)

    assert redacted["api_key"] == "[REDACTED_SECRET]"
    assert redacted["authorization"] == "[REDACTED_SECRET]"
    assert redacted["nested"]["raw_token"] == "[REDACTED_SECRET]"
    assert redacted["nested"]["tavily_key"] == "[REDACTED_SECRET]"
    assert redacted["nested"]["gemini"] == "[REDACTED_SECRET]"

    assert redacted["from_email"] == "[REDACTED_PRIVATE]"
    assert redacted["from_name"] == "[REDACTED_PRIVATE]"
    assert redacted["subject"] == "[REDACTED_PRIVATE]"
    assert redacted["snippet"] == "[REDACTED_PRIVATE]"
    assert redacted["body_clean"] == "[REDACTED_PRIVATE]"
    assert redacted["excerpt"] == "[REDACTED_PRIVATE]"
    assert redacted["master_cv"] == "[REDACTED_PRIVATE]"
    assert redacted["tailored_cv"] == "[REDACTED_PRIVATE]"
    assert redacted["cv_content"] == "[REDACTED_PRIVATE]"

    # Safe structural metadata remains observable for debugging
    assert redacted["domain"] == "email"
    assert redacted["chunk_index"] == 2
    assert redacted["status"] == "ok"
    assert redacted["rag_empty"] is False


def test_redact_trace_payload_preserves_public_news_excerpt() -> None:
    payload = {
        "evidence": [
            {
                "domain": "news",
                "source_id": "art-1",
                "title": "Public AI Release",
                "excerpt": "Groq announces fast inference hardware.",
            },
            {
                "domain": "email",
                "source_id": "mail-1",
                "title": "Offer Letter",
                "excerpt": "Salary details in confidential offer.",
            },
        ]
    }

    redacted = redact_trace_payload(payload)
    assert redacted["evidence"][0]["excerpt"] == "Groq announces fast inference hardware."
    assert redacted["evidence"][1]["excerpt"] == "[REDACTED_PRIVATE]"
    assert redacted["evidence"][1]["title"] == "[REDACTED_PRIVATE]"


async def test_langsmith_tracer_emits_redacted_events_to_sink_and_client() -> None:
    captured_client_runs: list[dict[str, Any]] = []

    class FakeLangSmithClient:
        def create_run(self, **kwargs: Any) -> None:
            captured_client_runs.append({"op": "create", **kwargs})

        def update_run(self, run_id: Any, **kwargs: Any) -> None:
            captured_client_runs.append({"op": "update", "id": run_id, **kwargs})

    settings = AgentSettings(
        _env_file=None,
        langsmith_tracing=True,
        langsmith_api_key=SecretStr("lsv2_pt_test_token_value"),
        langsmith_project="omnibrief-test",
    )
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(settings=settings, sink=sink, client=FakeLangSmithClient())

    async with tracer.trace_span(
        name="rag.query",
        run_type="retriever",
        inputs={
            "query": "interview deadline",
            "api_key": "gsk_should_never_leak",
            "body_clean": "Secret email text",
        },
        domain_hint="email",
    ) as span:
        span.set_outputs(
            {
                "status": "ok",
                "evidence": [
                    {
                        "domain": "email",
                        "source_id": "email-123",
                        "excerpt": "Reply before Friday 17:00",
                    }
                ],
            }
        )

    assert len(sink.events) == 1
    event = sink.events[0]
    assert event.name == "rag.query"
    assert event.project == "omnibrief-test"
    assert event.inputs["api_key"] == "[REDACTED_SECRET]"
    assert event.inputs["body_clean"] == "[REDACTED_PRIVATE]"
    assert event.inputs["query"] == "[REDACTED_PRIVATE]"
    assert event.outputs["status"] == "ok"
    assert event.outputs["evidence"][0]["excerpt"] == "[REDACTED_PRIVATE]"

    assert len(captured_client_runs) == 2
    assert captured_client_runs[0]["op"] == "create"
    assert captured_client_runs[0]["inputs"]["api_key"] == "[REDACTED_SECRET]"
    assert captured_client_runs[1]["op"] == "update"
    assert captured_client_runs[1]["outputs"]["evidence"][0]["excerpt"] == "[REDACTED_PRIVATE]"


def test_redact_trace_payload_catches_mid_string_secrets_and_mixed_domains() -> None:
    payload = {
        "note": "Authorization header Bearer abcdef1234567890 leaked",
        "env_line": "key=gsk_1234567890abcdef",
        "domains": ["news", "email"],
        "query": "salary negotiation offer letter",
        "status": "ok",
    }

    redacted = redact_trace_payload(payload)
    assert redacted["note"] == "[REDACTED_SECRET]"
    assert redacted["env_line"] == "[REDACTED_SECRET]"
    assert redacted["query"] == "[REDACTED_PRIVATE]"
    assert redacted["domains"] == ["news", "email"]
    assert redacted["status"] == "ok"


async def test_nested_trace_span_propagates_parent_trace_id_and_private_domain_hint() -> None:
    captured_client_runs: list[dict[str, Any]] = []

    class FakeLangSmithClient:
        def create_run(self, **kwargs: Any) -> None:
            captured_client_runs.append({"op": "create", **kwargs})

        def update_run(self, run_id: Any, **kwargs: Any) -> None:
            captured_client_runs.append({"op": "update", "id": run_id, **kwargs})

    settings = AgentSettings(
        _env_file=None,
        langsmith_tracing=True,
        langsmith_api_key=SecretStr("lsv2_pt_test_token_value"),
        langsmith_project="omnibrief-test",
    )
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(settings=settings, sink=sink, client=FakeLangSmithClient())

    async with tracer.trace_span(
        name="assistant.turn",
        run_type="chain",
        inputs={"query": "email salary summary"},
        domain_hint="email",
    ):
        async with tracer.trace_span(
            name="node.agent_node",
            run_type="chain",
            inputs={"step": 1, "query": "private salary text"},
        ):
            async with tracer.trace_span(
                name="llm.chat",
                run_type="llm",
                inputs={"model": "llama-3.3-70b-versatile", "message_count": 2},
            ) as llm_span:
                llm_span.set_outputs({"prompt_tokens": 120, "completion_tokens": 35})

    assert [ev.name for ev in sink.events] == ["llm.chat", "node.agent_node", "assistant.turn"]
    llm_ev, node_ev, root_ev = sink.events

    assert root_ev.trace_id == root_ev.run_id
    assert root_ev.parent_run_id is None
    assert node_ev.trace_id == root_ev.trace_id
    assert node_ev.parent_run_id == root_ev.run_id
    assert llm_ev.trace_id == root_ev.trace_id
    assert llm_ev.parent_run_id == node_ev.run_id
    assert llm_ev.dotted_order is not None and node_ev.dotted_order is not None
    assert llm_ev.dotted_order.startswith(f"{node_ev.dotted_order}.")
    assert "latency_ms" in llm_ev.metadata

    # Child span inherits private domain_hint from parent automatically
    assert node_ev.inputs["query"] == "[REDACTED_PRIVATE]"
    assert llm_ev.outputs["prompt_tokens"] == 120
    assert llm_ev.inputs["model"] == "llama-3.3-70b-versatile"

    create_calls = [c for c in captured_client_runs if c["op"] == "create"]
    assert len(create_calls) == 3
    assert create_calls[1]["parent_run_id"] == root_ev.run_id
    assert create_calls[2]["parent_run_id"] == node_ev.run_id


async def test_assistant_runtime_emits_nested_node_llm_and_tool_waterfall() -> None:
    actor = AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(sink=sink)
    engine = OmniBriefQueryEngine(
        chunk_store=InMemoryChunkStore(),
        embedding_port=FakeSemanticEmbeddingPort(),
        tracer=tracer,
    )
    model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                latency_ms=42,
                prompt_tokens=110,
                completion_tokens=20,
                tool_calls=(
                    ToolCallRequest(
                        id="c-news-1",
                        name="search_ai_news",
                        arguments={"query": "LangGraph", "limit": 5},
                    ),
                ),
            ),
            ChatModelResponse(
                content="Tin mới về LangGraph [1].",
                model="fake-groq",
                latency_ms=55,
                prompt_tokens=220,
                completion_tokens=30,
            ),
        ]
    )
    runtime = AssistantRuntime(
        settings=AgentSettings(_env_file=None),
        chat_model=model,
        query_engine=engine,
        news_port=_FakeNewsPort(uuid4()),
        email_port=_FakeEmailReadPort(uuid4()),
        jobs_port=_FakeJobsPort(uuid4()),
        web_search_port=_FakeWebSearchPort(),
        tracer=tracer,
        checkpointer=MemorySaver(),
    )

    res = await runtime.invoke_turn(
        actor=actor,
        session_id="trace-tree-test",
        user_message="Tóm tắt tin LangGraph",
    )
    assert "search_ai_news" in res.tool_calls

    by_name = {ev.name: ev for ev in sink.events}
    root = by_name["assistant.turn"]
    assert all(ev.trace_id == root.trace_id for ev in sink.events)
    assert by_name["node.intent_router"].parent_run_id == root.run_id
    assert by_name["node.memory_node"].parent_run_id == root.run_id
    assert by_name["node.tools_node"].parent_run_id == root.run_id
    assert by_name["tool.search_ai_news"].parent_run_id == by_name["node.tools_node"].run_id
    assert by_name["node.reflection_node"].parent_run_id == root.run_id

    llm_events = [ev for ev in sink.events if ev.name == "llm.chat"]
    agent_events = [ev for ev in sink.events if ev.name == "node.agent_node"]
    assert len(llm_events) == 2
    assert len(agent_events) == 2
    assert llm_events[0].parent_run_id == agent_events[0].run_id
    assert llm_events[1].parent_run_id == agent_events[1].run_id
