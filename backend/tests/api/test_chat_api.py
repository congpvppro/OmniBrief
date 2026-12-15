"""HTTP API & SSE contract tests for `/api/v1/chat/*` and RFC 9457 auth enforcement."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from agent.config import AgentSettings
from agent.contracts.rag import ChatModelResponse, ToolCallRequest
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer
from agent.rag.index import InMemoryChunkStore
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.rag.retriever import HybridRagRetriever
from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort
from agent.tests.test_wave1_tools_and_crag import _FakeWebSearchPort
from agent.workflows.graph import AssistantRuntime
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.core.actor import ActorContext
from app.infrastructure.http_safety import UnsafeOutboundUrlError
from app.main import create_app
from app.modules.chat.adapters import (
    FacadeEmailReadPort,
    FacadeJobsPort,
    FacadeNewsPort,
    InProcessChatAgentRunner,
)
from app.modules.chat.domain import ChatStreamEvent
from app.modules.chat.repository import InMemoryFallbackChatRepository
from app.modules.jobs.ports import RawJobCandidate
from tests.conftest import (
    FakeDatabaseHealthChecker,
    FakeJobSourceAdapter,
    InMemoryEmailRepository,
    InMemoryJobRepository,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_gmail_oauth_settings,
    make_test_llm_settings,
    make_test_settings,
)


async def _login_owner(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200


async def _fake_url_validator(url: str) -> str:
    if "127.0.0.1" in url or "localhost" in url:
        raise UnsafeOutboundUrlError("Localhost/private URL blocked.")
    return url


def _parse_sse_events(body: str) -> list[tuple[str, dict[str, object]]]:
    events: list[tuple[str, dict[str, object]]] = []
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data_lines.append(line.removeprefix("data:").strip())
        if data_lines:
            parsed = json.loads("\n".join(data_lines))
            if isinstance(parsed, dict):
                events.append((event_name, parsed))
    return events


class _FakeChatAgentRunner:
    """Deterministic `ChatAgentRunner` emitting scripted SSE progress + citations."""

    def __init__(self, *, evidence: list[dict[str, object]] | None = None) -> None:
        self.calls: list[tuple[UUID, UUID, str]] = []
        self._evidence = evidence or [
            {
                "source_kind": "article",
                "source_id": "art-1",
                "title": "OpenAI Releases Reasoning Upgrade",
                "url": "https://openai.com/news/reasoning-upgrade",
                "target_tab": "news",
                "snippet": "Improved coding and benchmark scores.",
            }
        ]

    async def stream_turn(
        self,
        *,
        actor: ActorContext,
        session_id: UUID,
        user_message: str,
    ) -> AsyncIterator[ChatStreamEvent]:
        self.calls.append((actor.user_id, session_id, user_message))
        yield ChatStreamEvent(
            kind="status",
            data={"node": "intent_router", "message": "Routing query"},
        )
        yield ChatStreamEvent(
            kind="tool_call",
            data={"tool": "search_ai_news", "status": "completed"},
        )
        yield ChatStreamEvent(
            kind="evidence",
            data={"evidence": self._evidence},
        )
        answer = "Summary based on OpenAI news [1]."
        yield ChatStreamEvent(kind="token", data={"delta": answer})
        yield ChatStreamEvent(
            kind="done",
            data={
                "session_id": str(session_id),
                "answer": answer,
                "evidence": self._evidence,
                "missing_info": [],
                "route_trace": ["intent_router", "memory_node", "agent_node", "tools_node"],
                "tool_calls": ["search_ai_news"],
            },
        )


class _ScriptedChatModel:
    """Minimal scripted LLM driving real `AssistantRuntime` tool calls."""

    def __init__(self, responses: list[ChatModelResponse]) -> None:
        self._responses = list(responses)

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
        del messages, tools, temperature
        if not self._responses:
            return ChatModelResponse(content="Hoàn tất.", model="fake-groq")
        return self._responses.pop(0)


class _AppBoundRuntimeRunner:
    """Binds `AssistantRuntime` to the app container's live module facades."""

    def __init__(
        self,
        *,
        chat_model: _ScriptedChatModel,
        owner_email: str,
    ) -> None:
        self._chat_model = chat_model
        self._owner_email = owner_email
        self._app: FastAPI | None = None

    def bind_app(self, app: FastAPI) -> None:
        self._app = app

    async def stream_turn(
        self,
        *,
        actor: ActorContext,
        session_id: UUID,
        user_message: str,
    ) -> AsyncIterator[ChatStreamEvent]:
        assert self._app is not None
        container = self._app.state.container
        settings = AgentSettings(
            tavily_api_key=None,
            langsmith_tracing=False,
            langsmith_api_key=None,
        )
        tracer = LangSmithTracer(sink=InMemoryTraceSink())
        query_engine = OmniBriefQueryEngine(
            retriever=HybridRagRetriever(
                chunk_store=InMemoryChunkStore(),
                embedding_port=FakeSemanticEmbeddingPort(),
            ),
            tracer=tracer,
            max_top_k=settings.max_rag_top_k,
        )
        runtime = AssistantRuntime(
            settings=settings,
            chat_model=self._chat_model,
            query_engine=query_engine,
            news_port=FacadeNewsPort(container.news_facade, owner_email=self._owner_email),
            email_port=FacadeEmailReadPort(container.email_facade, owner_email=self._owner_email),
            jobs_port=FacadeJobsPort(container.jobs_facade, owner_email=self._owner_email),
            web_search_port=_FakeWebSearchPort(),
            tracer=tracer,
            enable_llm_subnodes=False,
        )
        delegate = InProcessChatAgentRunner(runtime=runtime)
        async for ev in delegate.stream_turn(
            actor=actor,
            session_id=session_id,
            user_message=user_message,
        ):
            yield ev


@pytest.mark.asyncio
async def test_chat_endpoints_require_verified_actor_401() -> None:
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        job_repository=InMemoryJobRepository(),
        job_adapters={},
        chat_repository=InMemoryFallbackChatRepository(),
        chat_agent_runner=_FakeChatAgentRunner(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            for method, path, payload in (
                ("GET", "/api/v1/chat/sessions", None),
                ("POST", "/api/v1/chat/sessions", {"title": "Test"}),
                ("GET", "/api/v1/chat/sessions/00000000-0000-0000-0000-000000000001", None),
                ("DELETE", "/api/v1/chat/sessions/00000000-0000-0000-0000-000000000001", None),
                (
                    "POST",
                    "/api/v1/chat/sessions/00000000-0000-0000-0000-000000000001/messages",
                    {"content": "hello"},
                ),
            ):
                resp = await cli.request(method, path, json=payload)
                assert resp.status_code == 401
                assert resp.headers["content-type"].startswith("application/problem+json")
                assert resp.json()["code"] == "AUTH_REQUIRED"


@pytest.mark.asyncio
async def test_chat_session_crud_owner_scoping_and_sse_streaming() -> None:
    settings = make_test_settings()
    chat_repo = InMemoryFallbackChatRepository()
    other_session = await chat_repo.create_session(
        owner_id=uuid4(),
        title="Foreign owner chat",
        now=datetime.now(UTC),
    )
    runner = _FakeChatAgentRunner()
    app = create_app(
        settings=settings,
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        job_repository=InMemoryJobRepository(),
        job_adapters={},
        chat_repository=chat_repo,
        chat_agent_runner=runner,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            # Empty initial session list (other owner session excluded)
            list_resp = await cli.get("/api/v1/chat/sessions")
            assert list_resp.status_code == 200
            assert list_resp.json()["sessions"] == []

            # Foreign session ID must return 404
            foreign_resp = await cli.get(f"/api/v1/chat/sessions/{other_session.id}")
            assert foreign_resp.status_code == 404
            assert foreign_resp.json()["code"] == "CHAT_SESSION_NOT_FOUND"

            # Create session with default title so first prompt derives title
            create_resp = await cli.post("/api/v1/chat/sessions", json={})
            assert create_resp.status_code == 201
            session_id = create_resp.json()["id"]
            assert create_resp.json()["title"] == "New conversation"

            # Blank content rejected synchronously as 400 RFC 9457
            blank_resp = await cli.post(
                f"/api/v1/chat/sessions/{session_id}/messages",
                json={"content": "   "},
            )
            assert blank_resp.status_code == 400
            assert blank_resp.headers["content-type"].startswith("application/problem+json")
            assert blank_resp.json()["code"] == "CHAT_MESSAGE_INVALID"

            # Stream assistant response via SSE
            stream_resp = await cli.post(
                f"/api/v1/chat/sessions/{session_id}/messages",
                json={"content": "Summarize OpenAI reasoning news today"},
            )
            assert stream_resp.status_code == 200
            assert stream_resp.headers["content-type"].startswith("text/event-stream")
            events = _parse_sse_events(stream_resp.text)
            kinds = [kind for kind, _ in events]
            assert kinds == ["status", "tool_call", "evidence", "token", "done"]
            done_payload = events[-1][1]
            assert done_payload["answer"] == "Summary based on OpenAI news [1]."
            assert isinstance(done_payload["message_id"], str)
            assert len(runner.calls) == 1

            # Verify persisted session detail & derived title
            detail_resp = await cli.get(f"/api/v1/chat/sessions/{session_id}")
            assert detail_resp.status_code == 200
            detail = detail_resp.json()
            assert detail["session"]["title"] == "Summarize OpenAI reasoning news today"
            assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
            assert detail["messages"][1]["evidence"][0]["target_tab"] == "news"

            # Delete session & verify 404 afterward
            del_resp = await cli.delete(f"/api/v1/chat/sessions/{session_id}")
            assert del_resp.status_code == 204
            after_del = await cli.get(f"/api/v1/chat/sessions/{session_id}")
            assert after_del.status_code == 404


@pytest.mark.asyncio
async def test_chat_inprocess_assistant_runtime_bookmark_job_updates_jobs_facade() -> None:
    now = datetime.now(UTC)
    settings = make_test_settings()
    job_repo = InMemoryJobRepository()
    linkedin_adapter = FakeJobSourceAdapter(
        board_name="linkedin",
        candidates=[
            RawJobCandidate(
                board="linkedin",
                external_id="li-chat-1",
                apply_url="https://vn.linkedin.com/jobs/view/chat-ai-1",
                title="Senior AI Engineer",
                company="FPT Software",
                location_raw="TP.HCM",
                country="Vietnam",
                description_raw="<p>Build LangGraph assistants with FastAPI.</p>",
                posted_at=now,
                source_tags=("Python", "LangGraph"),
            )
        ],
    )
    scripted_model = _ScriptedChatModel(responses=[])
    runtime_runner = _AppBoundRuntimeRunner(
        chat_model=scripted_model,
        owner_email=settings.owner_email,
    )
    app = create_app(
        settings=settings,
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        job_repository=job_repo,
        job_adapters={"linkedin": linkedin_adapter},
        job_url_validator=_fake_url_validator,
        chat_repository=InMemoryFallbackChatRepository(),
        chat_agent_runner=runtime_runner,
    )
    runtime_runner.bind_app(app)

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)

            # Onboard & sync jobs so one posting exists with status="new"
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

            postings_resp = await cli.get("/api/v1/jobs/postings")
            assert postings_resp.status_code == 200
            items = postings_resp.json()["postings"]
            assert len(items) == 1
            job_id = items[0]["id"]
            assert items[0]["status"] == "new"

            # Script AssistantRuntime to call bookmark_job(posting_id=job_id) and confirm.
            scripted_model._responses.extend(
                [
                    ChatModelResponse(
                        content="",
                        tool_calls=(
                            ToolCallRequest(
                                id="call-bookmark-1",
                                name="bookmark_job",
                                arguments={"posting_id": job_id},
                            ),
                        ),
                        model="fake-groq",
                    ),
                    ChatModelResponse(
                        content="Đã bookmark job Senior AI Engineer tại FPT Software [1].",
                        model="fake-groq",
                    ),
                ]
            )

            session_resp = await cli.post("/api/v1/chat/sessions", json={"title": "Jobs Chat"})
            assert session_resp.status_code == 201
            session_id = session_resp.json()["id"]

            stream_resp = await cli.post(
                f"/api/v1/chat/sessions/{session_id}/messages",
                json={"content": "Bookmark job Senior AI Engineer ở FPT Software giúp tôi"},
            )
            assert stream_resp.status_code == 200
            events = _parse_sse_events(stream_resp.text)
            done = next(data for kind, data in events if kind == "done")
            tool_calls = done["tool_calls"]
            assert isinstance(tool_calls, list)
            assert "bookmark_job" in tool_calls
            evidence_list = done["evidence"]
            assert isinstance(evidence_list, list)
            assert any(item.get("domain") == "jobs" for item in evidence_list)

            # Verify status mutated in authoritative Jobs module
            after_jobs = await cli.get("/api/v1/jobs/postings")
            assert after_jobs.status_code == 200
            assert after_jobs.json()["postings"][0]["status"] == "saved"
