"""Regression tests for Groq HTTP 400 `tool_use_failed` diagnostics and recovery."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from agent.config import AgentSettings
from agent.models.llm import AgentLlmError, GroqOpenAICompatibleChatModel


def _make_settings(*, max_retries: int = 2) -> AgentSettings:
    return AgentSettings(
        _env_file=None,
        llm_base_url="https://api.groq.com/openai/v1",
        llm_api_key=SecretStr("gsk_test_secret_should_never_leak_12345"),
        llm_model="openai/gpt-oss-120b",
        llm_max_retries=max_retries,
    )


async def test_groq_tool_use_failed_400_retries_with_corrective_hint_and_succeeds() -> None:
    seen_payloads: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_payloads.append(body)
        if len(seen_payloads) == 1:
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": (
                            "Tool call validation failed: parameters for tool "
                            "rag_search_knowledge did not match schema: "
                            "errors: [`/query`: minLength: got 0, want 1]"
                        ),
                        "type": "invalid_request_error",
                        "code": "tool_use_failed",
                        "failed_generation": (
                            '{"name":"rag_search_knowledge","arguments":{"query":""}}'
                        ),
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-120b",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Recovered response after tool schema hint.",
                        }
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 12},
            },
        )

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        model = GroqOpenAICompatibleChatModel(settings=_make_settings(), http_client=client)
        resp = await model.complete(
            messages=[{"role": "user", "content": "ngày 15/12 có những tin gì"}],
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": "rag_search_knowledge",
                        "description": "Search knowledge",
                        "parameters": {
                            "type": "object",
                            "properties": {"query": {"type": "string"}},
                        },
                    },
                }
            ],
        )

    assert resp.content == "Recovered response after tool schema hint."
    assert len(seen_payloads) == 2
    assert len(seen_payloads[1]["messages"]) > len(seen_payloads[0]["messages"])
    assert "tool_use_failed" in seen_payloads[1]["messages"][-1]["content"]


async def test_groq_http_400_surfaces_safe_error_detail_without_leaking_secrets() -> None:
    call_count = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        _ = request
        return httpx.Response(
            400,
            json={
                "error": {
                    "message": (
                        "Invalid model requested; Bearer gsk_test_secret_should_never_leak_12345"
                    ),
                    "type": "invalid_request_error",
                    "code": "model_not_found",
                }
            },
        )

    transport = httpx.MockTransport(_handler)
    async with httpx.AsyncClient(transport=transport) as client:
        model = GroqOpenAICompatibleChatModel(
            settings=_make_settings(max_retries=2), http_client=client
        )
        with pytest.raises(AgentLlmError) as exc_info:
            await model.complete(messages=[{"role": "user", "content": "hello"}])

    # Non-tool_use_failed 400 should not waste retries
    assert call_count == 1
    msg = str(exc_info.value)
    assert "HTTP 400" in msg
    assert "model_not_found" in msg
    assert "gsk_test_secret_should_never_leak_12345" not in msg


async def test_agent_node_prompt_does_not_advertise_tavily_when_unconfigured() -> None:
    from uuid import uuid4

    from langgraph.checkpoint.memory import MemorySaver

    from agent.contracts.actor import AgentActor
    from agent.contracts.rag import ChatModelResponse
    from agent.rag.index import InMemoryChunkStore
    from agent.rag.query_engine import OmniBriefQueryEngine
    from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort
    from agent.tests.test_wave1_tools_and_crag import (
        _FakeEmailReadPort,
        _FakeJobsPort,
        _FakeNewsPort,
        _FakeWebSearchPort,
    )
    from agent.workflows.graph import AssistantRuntime

    captured_system_prompts: list[str] = []
    captured_tool_names: list[list[str]] = []

    class _CapturingChatModel:
        @property
        def is_configured(self) -> bool:
            return True

        async def complete(
            self,
            *,
            messages: Any,
            tools: Any = None,
            temperature: float = 0.1,
        ) -> ChatModelResponse:
            _ = temperature
            if tools is not None:
                captured_system_prompts.append(str(messages[0].get("content", "")))
                captured_tool_names.append(
                    [str(t.get("function", {}).get("name", "")) for t in tools]
                )
            return ChatModelResponse(content="Thiếu dữ liệu.", model="fake-groq")

    class _UnconfiguredWebSearchPort(_FakeWebSearchPort):
        @property
        def is_configured(self) -> bool:
            return False

    unconfigured_web = _UnconfiguredWebSearchPort()

    runtime = AssistantRuntime(
        settings=AgentSettings(_env_file=None),
        chat_model=_CapturingChatModel(),
        query_engine=OmniBriefQueryEngine(
            chunk_store=InMemoryChunkStore(),
            embedding_port=FakeSemanticEmbeddingPort(),
        ),
        news_port=_FakeNewsPort(uuid4()),
        email_port=_FakeEmailReadPort(uuid4()),
        jobs_port=_FakeJobsPort(uuid4()),
        web_search_port=unconfigured_web,
        checkpointer=MemorySaver(),
    )

    await runtime.invoke_turn(
        actor=AgentActor(
            user_id=uuid4(),
            email="owner@omnibrief.local",
            auth_mode="dev_auto_login",
        ),
        session_id="no-tavily-prompt-test",
        user_message="ngày 15/12 có những tin gì",
    )

    assert len(captured_system_prompts) == 1
    assert "tavily_web_search" not in captured_tool_names[0]
    assert (
        "Public web fallback (`tavily_web_search`) is permitted" not in captured_system_prompts[0]
    )


async def test_google_openai_compat_thought_extra_content_and_errors() -> None:
    from uuid import uuid4

    from langgraph.checkpoint.memory import MemorySaver

    from agent.contracts.actor import AgentActor
    from agent.contracts.rag import ChatModelResponse, ToolCallRequest
    from agent.rag.index import InMemoryChunkStore
    from agent.rag.query_engine import OmniBriefQueryEngine
    from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort
    from agent.tests.test_wave1_tools_and_crag import (
        _FakeEmailReadPort,
        _FakeJobsPort,
        _FakeNewsPort,
        _FakeWebSearchPort,
    )
    from agent.workflows.graph import AssistantRuntime

    # 1. ChatModel strips <thought> blocks and preserves extra_content on ToolCallRequest
    def _ok_handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(
            200,
            json={
                "model": "gemma-4-31b-it",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "<thought>Internal plan</thought>\nFinal clean reply.",
                            "tool_calls": [
                                {
                                    "id": "call_gem_1",
                                    "type": "function",
                                    "extra_content": {"google": {"thought_signature": "sig-123"}},
                                    "function": {
                                        "name": "rag_search_knowledge",
                                        "arguments": '{"query": "AI"}',
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ok_handler)) as client:
        model = GroqOpenAICompatibleChatModel(
            settings=AgentSettings(
                _env_file=None,
                llm_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                llm_api_key=SecretStr("AIza_test_secret_123456"),
                llm_model="gemma-4-31b-it",
                llm_max_retries=0,
            ),
            http_client=client,
        )
        resp = await model.complete(messages=[{"role": "user", "content": "hi"}])
    assert resp.content == "Final clean reply."
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].extra_content == {"google": {"thought_signature": "sig-123"}}

    # 2. Google JSON-array error body is parsed into AgentLlmError message
    def _err_handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(
            400,
            json=[{"error": {"code": "invalid_argument", "message": "Bad request payload"}}],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_err_handler)) as client:
        model = GroqOpenAICompatibleChatModel(
            settings=AgentSettings(
                _env_file=None,
                llm_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
                llm_api_key=SecretStr("AIza_test_secret_123456"),
                llm_model="gemini-2.5-flash",
                llm_max_retries=0,
            ),
            http_client=client,
        )
        with pytest.raises(AgentLlmError) as exc_info:
            await model.complete(messages=[{"role": "user", "content": "hi"}])
    assert "invalid_argument" in str(exc_info.value)
    assert "Bad request payload" in str(exc_info.value)

    # 3. AssistantRuntime forwards extra_content into turn-2 assistant tool_calls history
    turn_messages: list[list[dict[str, Any]]] = []

    class _ExtraContentChatModel:
        @property
        def is_configured(self) -> bool:
            return True

        async def complete(
            self,
            *,
            messages: Any,
            tools: Any = None,
            temperature: float = 0.1,
        ) -> ChatModelResponse:
            _ = (tools, temperature)
            turn_messages.append(list(messages))
            if len(turn_messages) == 1:
                return ChatModelResponse(
                    content="",
                    model="gemini-2.5-flash",
                    tool_calls=(
                        ToolCallRequest(
                            id="tc-sig-1",
                            name="rag_search_knowledge",
                            arguments={"query": "AI"},
                            extra_content={"google": {"thought_signature": "sig-roundtrip"}},
                        ),
                    ),
                )
            return ChatModelResponse(content="Done.", model="gemini-2.5-flash")

    runtime = AssistantRuntime(
        settings=AgentSettings(_env_file=None),
        chat_model=_ExtraContentChatModel(),
        query_engine=OmniBriefQueryEngine(
            chunk_store=InMemoryChunkStore(),
            embedding_port=FakeSemanticEmbeddingPort(),
        ),
        news_port=_FakeNewsPort(uuid4()),
        email_port=_FakeEmailReadPort(uuid4()),
        jobs_port=_FakeJobsPort(uuid4()),
        web_search_port=_FakeWebSearchPort(),
        checkpointer=MemorySaver(),
    )
    await runtime.invoke_turn(
        actor=AgentActor(
            user_id=uuid4(),
            email="owner@omnibrief.local",
            auth_mode="dev_auto_login",
        ),
        session_id="extra-content-roundtrip",
        user_message="tin ai",
    )
    assert len(turn_messages) >= 2
    forwarded = [
        tc
        for m in turn_messages[1]
        if m.get("role") == "assistant"
        for tc in m.get("tool_calls", [])
    ]
    assert len(forwarded) == 1
    assert forwarded[0]["extra_content"] == {"google": {"thought_signature": "sig-roundtrip"}}
