"""TDD tests for Ticket 8: CV tools, Master CV immutability, cloud gate & TRACE-03 redaction."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

from langgraph.checkpoint.memory import MemorySaver

from agent.config import AgentSettings
from agent.contracts.actor import AgentActor
from agent.contracts.rag import ChatModelResponse, ToolCallRequest
from agent.contracts.tools import (
    MasterCvItem,
    TailoredCvDiffItem,
    TailoredCvItem,
)
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer
from agent.rag.index import InMemoryChunkStore
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.rag.retriever import HybridRagRetriever
from agent.tests.test_assistant_graph import _ScriptedChatModel
from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort
from agent.tests.test_wave1_tools_and_crag import (
    _FakeEmailReadPort,
    _FakeJobsPort,
    _FakeNewsPort,
    _FakeWebSearchPort,
)
from agent.tools.cv import build_cv_tools
from agent.workflows.graph import AssistantRuntime


class _FakeCvPort:
    """In-memory fake implementing read-only Master CV + Tailored CV creation."""

    def __init__(self, master: MasterCvItem | None) -> None:
        self._master = master
        self.tailored: list[TailoredCvItem] = []

    async def get_master_cv(self, *, owner_id: UUID) -> MasterCvItem | None:
        _ = owner_id
        return self._master

    async def save_tailored_cv(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID,
        job_title: str,
        company: str,
        tailored_markdown: str,
        diffs: list[TailoredCvDiffItem],
        match_summary: dict[str, object],
        confirmed_facts: list[str] | None = None,
    ) -> TailoredCvItem:
        _ = owner_id
        assert self._master is not None
        item = TailoredCvItem(
            id=uuid4(),
            job_posting_id=job_posting_id,
            master_cv_id=self._master.id,
            master_cv_hash=self._master.content_hash,
            job_title=job_title,
            company=company,
            tailored_markdown=tailored_markdown,
            diffs=tuple(diffs),
            match_summary=dict(match_summary),
            confirmed_facts=tuple(confirmed_facts or ()),
            created_at=datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        self.tailored.append(item)
        return item

    async def list_tailored_cvs(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID | None = None,
        limit: int = 20,
    ) -> list[TailoredCvItem]:
        _ = owner_id
        rows = [
            item
            for item in self.tailored
            if job_posting_id is None or item.job_posting_id == job_posting_id
        ]
        return rows[:limit]


def _make_actor() -> AgentActor:
    return AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )


def _sample_master(canary: str = "PRIVATE_CV_SSN_7741") -> MasterCvItem:
    now = datetime(2026, 12, 15, 8, 0, tzinfo=UTC)
    md = (
        f"# Candidate Profile ({canary})\n"
        "- Built production Python, FastAPI, PostgreSQL pgvector, and LangGraph systems.\n"
        "- Designed hybrid RAG evaluation suites."
    )
    return MasterCvItem(
        id=uuid4(),
        title="Master CV 2026",
        content_markdown=md,
        source_format="markdown",
        source_filename="master.md",
        content_hash="abc123masterhash",
        created_at=now,
        updated_at=now,
    )


async def test_analyze_cv_match_and_tailor_preserve_master_cv_and_redact_traces() -> None:
    actor = _make_actor()
    canary = "PRIVATE_CV_SECRET_LINE_8821"
    master = _sample_master(canary)
    initial_md = master.content_markdown
    initial_hash = master.content_hash

    cv_port = _FakeCvPort(master)
    job_id = uuid4()
    jobs_port = _FakeJobsPort(job_id)
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(sink=sink)

    tools = {
        t.name: t
        for t in build_cv_tools(
            cv_port=cv_port,
            jobs_port=jobs_port,
            actor=actor,
            tracer=tracer,
        )
    }

    match_raw = json.loads(await tools["analyze_cv_match"].ainvoke({"posting_id": str(job_id)}))
    assert match_raw["status"] == "ok"
    assert match_raw["master_cv_readonly"] is True
    matched_reqs = [
        item["requirement"].lower() for item in match_raw["match"]["matched_requirements"]
    ]
    assert any("python" in r or "langgraph" in r for r in matched_reqs)
    assert match_raw["match"]["gaps"], "JD skill pgvector/FastAPI vs unverified gap should surface"

    tailor_raw = json.loads(
        await tools["tailor_cv_for_job"].ainvoke(
            {
                "posting_id": str(job_id),
                "confirmed_facts": ["Maintained 99.9% uptime SLA in 2025."],
                "focus_notes": "Emphasize LangGraph orchestration.",
            }
        )
    )
    assert tailor_raw["status"] == "ok"
    assert tailor_raw["master_cv_readonly"] is True
    assert len(cv_port.tailored) == 1
    assert "99.9% uptime SLA" in cv_port.tailored[0].tailored_markdown
    assert any(d.grounded_in == "owner_confirmed" for d in cv_port.tailored[0].diffs)

    # Master CV object itself must remain byte-for-byte immutable
    after_master = await cv_port.get_master_cv(owner_id=actor.user_id)
    assert after_master is not None
    assert after_master.content_markdown == initial_md
    assert after_master.content_hash == initial_hash

    # TRACE-03: No raw Master CV canary string may appear anywhere in trace events
    assert len(sink.events) == 2
    for ev in sink.events:
        assert canary not in repr(ev.inputs)
        assert canary not in repr(ev.outputs)
        assert canary not in repr(ev.metadata)


async def test_graph_enforces_cloud_cv_gate_and_blocks_tavily_for_cv() -> None:
    actor = _make_actor()
    master = _sample_master()
    cv_port = _FakeCvPort(master)
    job_id = uuid4()
    web_port = _FakeWebSearchPort()
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(sink=sink)
    engine = OmniBriefQueryEngine(
        retriever=HybridRagRetriever(
            chunk_store=InMemoryChunkStore(),
            embedding_port=FakeSemanticEmbeddingPort(),
        ),
        tracer=tracer,
    )

    # When cloud LLM is enabled and allow_cloud_for_cv=False, turn must block safely
    blocked_model = _ScriptedChatModel([])
    blocked_runtime = AssistantRuntime(
        settings=AgentSettings(
            _env_file=None,
            llm_base_url="https://api.groq.com/openai/v1",
            allow_cloud_for_cv=False,
        ),
        chat_model=blocked_model,
        query_engine=engine,
        news_port=_FakeNewsPort(uuid4()),
        email_port=_FakeEmailReadPort(uuid4()),
        jobs_port=_FakeJobsPort(job_id),
        web_search_port=web_port,
        cv_port=cv_port,
        tracer=tracer,
        checkpointer=MemorySaver(),
    )
    blocked_res = await blocked_runtime.invoke_turn(
        actor=actor,
        session_id="cv-blocked",
        user_message="Đánh giá CV Match giúp tôi với job Senior AI Engineer",
    )
    assert "AGENT_ALLOW_CLOUD_FOR_CV=false" in blocked_res.answer
    assert blocked_model.calls == []

    # When allow_cloud_for_cv=True, CV tools execute and Tavily stays forbidden
    allowed_model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="c-cv-1",
                        name="analyze_cv_match",
                        arguments={"posting_id": str(job_id)},
                    ),
                ),
            ),
            ChatModelResponse(
                content="Đã phân tích CV Match cho Senior AI Engineer [1].",
                model="fake-groq",
            ),
        ]
    )
    allowed_runtime = AssistantRuntime(
        settings=AgentSettings(
            _env_file=None,
            llm_base_url="https://api.groq.com/openai/v1",
            allow_cloud_for_cv=True,
        ),
        chat_model=allowed_model,
        query_engine=engine,
        news_port=_FakeNewsPort(uuid4()),
        email_port=_FakeEmailReadPort(uuid4()),
        jobs_port=_FakeJobsPort(job_id),
        web_search_port=web_port,
        cv_port=cv_port,
        tracer=tracer,
        checkpointer=MemorySaver(),
    )
    ok_res = await allowed_runtime.invoke_turn(
        actor=actor,
        session_id="cv-allowed",
        user_message="Hãy chạy analyze_cv_match giúp tôi",
    )
    assert "analyze_cv_match" in ok_res.tool_calls
    assert "tavily_web_search" not in allowed_model.calls[0]["tool_names"]
    assert web_port.calls == []
