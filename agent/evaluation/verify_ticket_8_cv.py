"""Live Groq + LangSmith APAC verification script for Ticket 8 (CV Match & Tailored CV)."""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from agent.config import AgentSettings  # noqa: E402
from agent.contracts.actor import AgentActor  # noqa: E402
from agent.contracts.rag import RagFilters  # noqa: E402
from agent.contracts.tools import (  # noqa: E402
    JobDetailItem,
    JobItem,
    MasterCvItem,
    TailoredCvDiffItem,
    TailoredCvItem,
)
from agent.models.embedding import OpenAICompatibleEmbeddingAdapter  # noqa: E402
from agent.models.llm import AgentLlmError, create_chat_model  # noqa: E402
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer  # noqa: E402
from agent.rag.index import InMemoryChunkStore, RagIndexer  # noqa: E402
from agent.rag.ingestion import build_master_cv_document  # noqa: E402
from agent.rag.query_engine import OmniBriefQueryEngine  # noqa: E402
from agent.rag.retriever import HybridRagRetriever  # noqa: E402
from agent.tests.test_wave1_tools_and_crag import (  # noqa: E402
    _FakeEmailReadPort,
    _FakeNewsPort,
    _FakeWebSearchPort,
)
from agent.workflows.graph import AssistantRuntime, AssistantTurnResult  # noqa: E402


class _EvalCvPort:
    def __init__(self, master: MasterCvItem) -> None:
        self.master = master
        self.tailored: list[TailoredCvItem] = []

    async def get_master_cv(self, *, owner_id: UUID) -> MasterCvItem | None:
        del owner_id
        return self.master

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
        del owner_id
        item = TailoredCvItem(
            id=uuid4(),
            job_posting_id=job_posting_id,
            master_cv_id=self.master.id,
            master_cv_hash=self.master.content_hash,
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
        del owner_id, job_posting_id
        return self.tailored[:limit]


class _EvalJobsPort:
    def __init__(self, job: JobDetailItem) -> None:
        self._job = job

    async def search_jobs(
        self,
        *,
        owner_id: UUID,
        query: str = "",
        role_category: str | None = None,
        work_mode: str | None = None,
        limit: int = 10,
    ) -> list[JobItem]:
        del owner_id, query, role_category, work_mode, limit
        return [self._job]

    async def get_job_detail(self, *, owner_id: UUID, posting_id: UUID) -> JobDetailItem | None:
        del owner_id
        return self._job if posting_id == self._job.id else None

    async def get_job_by_url(self, *, owner_id: UUID, apply_url: str) -> JobDetailItem | None:
        del owner_id
        return self._job if apply_url == self._job.apply_url else None

    async def bookmark_job(self, *, owner_id: UUID, posting_id: UUID) -> JobItem:
        del owner_id, posting_id
        return self._job


async def _invoke_with_429_cooldown(
    runtime: AssistantRuntime,
    *,
    actor: AgentActor,
    session_id: str,
    user_message: str,
) -> AssistantTurnResult:
    for attempt in range(3):
        try:
            return await runtime.invoke_turn(
                actor=actor,
                session_id=session_id,
                user_message=user_message,
            )
        except AgentLlmError as exc:
            if "429" in str(exc) and attempt < 2:
                await asyncio.sleep(22.0)
                continue
            raise
    raise AssertionError("Unreachable")


async def run_verification() -> int:
    settings = AgentSettings(allow_cloud_for_cv=True)
    chat_model = create_chat_model(settings)
    if not chat_model.is_configured:
        print("LLM_API_KEY is not configured in .env; skipping live Groq CV verification.")
        return 1

    actor = AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )
    canary = "PRIVATE_CV_CANARY_4409"
    now = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
    master = MasterCvItem(
        id=uuid4(),
        title="Master CV 2026",
        content_markdown=(
            f"# Nguyen Van A ({canary})\n"
            "## Skills\nPython, FastAPI, PostgreSQL, pgvector, LangGraph\n"
            "## Experience\n"
            "- Lead AI Platform Engineer: Built Agentic RAG pipelines with LangGraph and pgvector."
        ),
        source_format="markdown",
        source_filename="master_cv.md",
        content_hash="master-cv-hash-eval-08",
        created_at=now,
        updated_at=now,
    )
    job = JobDetailItem(
        id=uuid4(),
        primary_board="linkedin",
        apply_url="https://jobs.example.com/senior-ai-agent-engineer",
        title="Senior AI Agent Engineer",
        company="OmniAI Labs",
        location_raw="Remote",
        role_category="ai_ml",
        work_mode="remote",
        seniority="senior",
        employment_type="full_time",
        salary_min=None,
        salary_max=None,
        salary_currency=None,
        salary_raw=None,
        skills=("Python", "LangGraph", "pgvector", "Kubernetes"),
        status="new",
        is_expired=False,
        posted_at=now,
        description_clean=(
            "Requirements:\n"
            "- Production Python, LangGraph, and pgvector RAG systems.\n"
            "- Kubernetes multi-region deployment experience."
        ),
    )

    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(settings=settings, sink=sink)
    embedder = OpenAICompatibleEmbeddingAdapter(settings=settings)
    store = InMemoryChunkStore()
    indexer = RagIndexer(chunk_store=store, embedding_port=embedder)
    await indexer.upsert_document(
        build_master_cv_document(
            owner_id=actor.user_id,
            master_cv_id=master.id,
            title=master.title,
            content_markdown=master.content_markdown,
            updated_at=now,
        )
    )
    engine = OmniBriefQueryEngine(
        retriever=HybridRagRetriever(chunk_store=store, embedding_port=embedder),
        tracer=tracer,
        max_top_k=settings.max_rag_top_k,
    )
    rag_check = await engine.query(
        actor=actor,
        query="LangGraph pgvector experience",
        filters=RagFilters(domains=("cv",)),
        top_k=2,
    )
    assert not rag_check.rag_empty, "Expected Master CV chunks to be retrievable via RAG"

    cv_port = _EvalCvPort(master)
    web_port = _FakeWebSearchPort()
    runtime = AssistantRuntime(
        settings=settings,
        chat_model=chat_model,
        query_engine=engine,
        news_port=_FakeNewsPort(uuid4()),
        email_port=_FakeEmailReadPort(uuid4()),
        jobs_port=_EvalJobsPort(job),
        web_search_port=web_port,
        cv_port=cv_port,
        cv_llm=chat_model,
        tracer=tracer,
        enable_llm_subnodes=False,
    )

    # 1. Live Groq + analyze_cv_match
    match_res = await _invoke_with_429_cooldown(
        runtime,
        actor=actor,
        session_id="eval-cv-match",
        user_message=(
            f"Hãy gọi analyze_cv_match với posting_id `{job.id}` để đánh giá CV Match "
            "của tôi cho job Senior AI Agent Engineer."
        ),
    )
    assert "analyze_cv_match" in match_res.tool_calls, (
        f"Expected analyze_cv_match, got {match_res.tool_calls}"
    )
    assert web_port.calls == [], "Tavily must remain blocked for CV turns"
    print(f"==> [Ticket 8 analyze_cv_match PASS] tools={match_res.tool_calls}")

    # 2. Live Groq + tailor_cv_for_job (cooldown briefly to avoid Groq free-tier TPM 429)
    await asyncio.sleep(5.0)
    tailor_res = await _invoke_with_429_cooldown(
        runtime,
        actor=actor,
        session_id="eval-cv-tailor",
        user_message=(
            f"Hãy gọi tailor_cv_for_job với posting_id `{job.id}` để tạo Tailored CV "
            "cho job Senior AI Agent Engineer."
        ),
    )
    assert "tailor_cv_for_job" in tailor_res.tool_calls, (
        f"Expected tailor_cv_for_job, got {tailor_res.tool_calls}"
    )
    tailor_spans = [ev for ev in sink.events if ev.name == "tool.tailor_cv_for_job"]
    assert len(cv_port.tailored) == 1, (
        f"Expected 1 tailored CV, got {len(cv_port.tailored)}; spans={tailor_spans}; "
        f"answer={tailor_res.answer[:200]}"
    )
    assert master.content_markdown.startswith(f"# Nguyen Van A ({canary})")
    assert master.content_hash == "master-cv-hash-eval-08"

    # 3. TRACE-03 Redaction check across all LangSmith spans
    for ev in sink.events:
        assert canary not in repr(ev.inputs), f"Leaked CV canary in span inputs: {ev.name}"
        assert canary not in repr(ev.outputs), f"Leaked CV canary in span outputs: {ev.name}"
        assert canary not in repr(ev.metadata), f"Leaked CV canary in span metadata: {ev.name}"
    print(
        f"==> [Ticket 8 tailor_cv_for_job + TRACE-03 PASS] tailored={len(cv_port.tailored)} "
        f"spans={len(sink.events)} langsmith_cloud={tracer.is_cloud_export_enabled} "
        f"project={tracer.project}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_verification()))
