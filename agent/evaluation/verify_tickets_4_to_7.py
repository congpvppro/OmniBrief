"""Live verification script for Tickets 4-7 (LangGraph, CRAG, Wave 1 tools, LangSmith APAC)."""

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
from agent.contracts.tools import (  # noqa: E402
    EmailItem,
    EmailThreadItem,
    JobDetailItem,
    JobItem,
    NewsArticleFull,
    NewsArticleItem,
    TrendingRepoItem,
    WebSearchHit,
)
from agent.models.embedding import OpenAICompatibleEmbeddingAdapter  # noqa: E402
from agent.models.llm import AgentLlmError, create_chat_model  # noqa: E402
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer  # noqa: E402
from agent.rag.index import InMemoryChunkStore, RagIndexer  # noqa: E402
from agent.rag.ingestion import build_news_document  # noqa: E402
from agent.rag.query_engine import OmniBriefQueryEngine  # noqa: E402
from agent.rag.retriever import HybridRagRetriever  # noqa: E402
from agent.tools.email import build_email_read_tools  # noqa: E402
from agent.tools.search.web_search import HttpTavilyClient  # noqa: E402
from agent.workflows.graph import AssistantRuntime, AssistantTurnResult  # noqa: E402


class _EvalNewsPort:
    def __init__(self, articles: list[NewsArticleItem]) -> None:
        self._articles = articles

    async def search_news(
        self, *, owner_id: UUID, query: str, limit: int = 10
    ) -> list[NewsArticleItem]:
        del owner_id, query
        return self._articles[:limit]

    async def get_article_detail(
        self, *, owner_id: UUID, article_id: UUID
    ) -> NewsArticleFull | None:
        del owner_id
        for item in self._articles:
            if item.id == article_id:
                return NewsArticleFull(
                    id=item.id,
                    title=item.title,
                    source_name=item.source_name,
                    source_type=item.source_type,
                    summary=item.summary,
                    canonical_url=item.canonical_url,
                    tags=item.tags,
                    importance_score=item.importance_score,
                    signal_heat_count=item.signal_heat_count,
                    published_at=item.published_at,
                    raw_content=item.summary,
                )
        return None

    async def list_trending_repos(
        self, *, owner_id: UUID, limit: int = 10
    ) -> list[TrendingRepoItem]:
        del owner_id, limit
        return []


class _EvalEmailPort:
    def __init__(self, items: list[EmailItem]) -> None:
        self._items = items

    async def search_emails(
        self,
        *,
        owner_id: UUID,
        query: str,
        limit: int = 10,
        include_spam: bool = False,
    ) -> list[EmailItem]:
        del owner_id, include_spam
        q = query.strip().lower()
        matched = [
            it for it in self._items if not q or q in it.subject.lower() or q in it.snippet.lower()
        ]
        return matched[:limit]

    async def get_email_thread(self, *, owner_id: UUID, thread_id: str) -> EmailThreadItem | None:
        del owner_id, thread_id
        return None


class _EvalJobsPort:
    def __init__(self, jobs: list[JobItem]) -> None:
        self._jobs = {job.id: job for job in jobs}
        self.saved_ids: list[UUID] = []

    async def search_jobs(
        self,
        *,
        owner_id: UUID,
        query: str = "",
        role_category: str | None = None,
        work_mode: str | None = None,
        limit: int = 10,
    ) -> list[JobItem]:
        del owner_id, role_category, work_mode
        q = query.strip().lower()
        rows = list(self._jobs.values())
        if q:
            filtered = [
                j
                for j in rows
                if q in j.title.lower()
                or q in j.company.lower()
                or any(w in j.title.lower() for w in q.split() if len(w) > 2)
            ]
            rows = filtered or rows
        return rows[:limit]

    async def get_job_detail(self, *, owner_id: UUID, posting_id: UUID) -> JobDetailItem | None:
        del owner_id
        j = self._jobs.get(posting_id)
        if j is None:
            return None
        return JobDetailItem(
            id=j.id,
            primary_board=j.primary_board,
            apply_url=j.apply_url,
            title=j.title,
            company=j.company,
            location_raw=j.location_raw,
            role_category=j.role_category,
            work_mode=j.work_mode,
            seniority=j.seniority,
            employment_type=j.employment_type,
            salary_min=j.salary_min,
            salary_max=j.salary_max,
            salary_currency=j.salary_currency,
            salary_raw=j.salary_raw,
            skills=j.skills,
            status=j.status,
            is_expired=j.is_expired,
            expires_at=j.expires_at,
            posted_at=j.posted_at,
            description_clean="Build LangGraph assistants and LlamaIndex RAG pipelines.",
        )

    async def get_job_by_url(self, *, owner_id: UUID, apply_url: str) -> JobDetailItem | None:
        del owner_id, apply_url
        return None

    async def bookmark_job(self, *, owner_id: UUID, posting_id: UUID) -> JobItem:
        del owner_id
        existing = self._jobs[posting_id]
        updated = JobItem(
            id=existing.id,
            primary_board=existing.primary_board,
            apply_url=existing.apply_url,
            title=existing.title,
            company=existing.company,
            location_raw=existing.location_raw,
            role_category=existing.role_category,
            work_mode=existing.work_mode,
            seniority=existing.seniority,
            employment_type=existing.employment_type,
            salary_min=existing.salary_min,
            salary_max=existing.salary_max,
            salary_currency=existing.salary_currency,
            salary_raw=existing.salary_raw,
            skills=existing.skills,
            status="saved",
            is_expired=existing.is_expired,
            expires_at=existing.expires_at,
            posted_at=existing.posted_at,
        )
        self._jobs[posting_id] = updated
        self.saved_ids.append(posting_id)
        return updated


class _EvalFallbackWebSearch:
    @property
    def is_configured(self) -> bool:
        return True

    async def search(self, *, query: str, max_results: int = 5) -> list[WebSearchHit]:
        del max_results
        return [
            WebSearchHit(
                title="Anthropic Model Context Protocol (MCP)",
                url="https://modelcontextprotocol.io/introduction",
                content=(
                    f"Public reference for `{query}`: MCP is an open protocol standardizing "
                    "tool and context integrations for LLM applications."
                ),
                score=0.93,
                published_date="2026-12-10",
            )
        ]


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
    settings = AgentSettings()
    chat_model = create_chat_model(settings)
    if not chat_model.is_configured:
        print("LLM_API_KEY is not configured in .env; skipping live Groq check.")
        return 1

    actor = AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(settings=settings, sink=sink)
    embedder = OpenAICompatibleEmbeddingAdapter(settings=settings)
    store = InMemoryChunkStore()
    indexer = RagIndexer(chunk_store=store, embedding_port=embedder)

    now = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)
    news_id = uuid4()
    await indexer.upsert_document(
        build_news_document(
            owner_id=actor.user_id,
            article_id=news_id,
            title="DeepSeek MoE Inference Optimization 2026",
            canonical_url="https://ai.example.com/deepseek-moe",
            summary="Sparsely activated MoE cuts active FLOPs by 70%.",
            raw_content=(
                "Sparsely activated Mixture-of-Experts cuts inference compute significantly."
            ),
            source_name="AI Lab Blog",
            source_type="rss",
            published_at=now,
        )
    )

    job_id = uuid4()
    news_port = _EvalNewsPort(
        [
            NewsArticleItem(
                id=news_id,
                title="DeepSeek MoE Inference Optimization 2026",
                source_name="AI Lab Blog",
                source_type="rss",
                summary="Sparsely activated MoE cuts active FLOPs by 70%.",
                canonical_url="https://ai.example.com/deepseek-moe",
                tags=("moe", "llm"),
                importance_score=92,
                signal_heat_count=4,
                published_at=now,
            )
        ]
    )
    email_port = _EvalEmailPort(
        [
            EmailItem(
                id=uuid4(),
                gmail_message_id="eval-gm-1",
                thread_id="th-secret-1",
                from_name="Partner Recruiter",
                from_email="recruiter@partner.ai",
                from_domain="partner.ai",
                subject="CONFIDENTIAL_PASSCODE_991 Interview",
                snippet="CONFIDENTIAL_PASSCODE_991 body excerpt.",
                body_clean="CONFIDENTIAL_PASSCODE_991 full private interview schedule.",
                received_at=now,
                is_read=False,
                tray="needs_reply",
                topic="career",
                urgency=5,
                is_handled=False,
            )
        ]
    )
    jobs_port = _EvalJobsPort(
        [
            JobItem(
                id=job_id,
                primary_board="linkedin",
                apply_url="https://jobs.example.com/omniai-agent",
                title="Senior AI Agent Engineer",
                company="OmniAI Labs",
                location_raw="Remote APAC",
                role_category="ai_ml",
                work_mode="remote",
                seniority="senior",
                employment_type="full_time",
                salary_min=None,
                salary_max=None,
                salary_currency=None,
                salary_raw=None,
                skills=("python", "langgraph"),
                status="new",
                is_expired=False,
                posted_at=now,
            )
        ]
    )
    web_port = (
        HttpTavilyClient(settings=settings)
        if settings.tavily_api_key is not None
        else _EvalFallbackWebSearch()
    )

    query_engine = OmniBriefQueryEngine(
        retriever=HybridRagRetriever(chunk_store=store, embedding_port=embedder),
        tracer=tracer,
        max_top_k=settings.max_rag_top_k,
    )
    runtime = AssistantRuntime(
        settings=settings,
        chat_model=chat_model,
        query_engine=query_engine,
        news_port=news_port,
        email_port=email_port,
        jobs_port=jobs_port,
        web_search_port=web_port,
        tracer=tracer,
        enable_llm_subnodes=False,
    )

    # 1. Clarification node
    clarify_res = await _invoke_with_429_cooldown(
        runtime, actor=actor, session_id="eval-clarify", user_message="giúp tôi"
    )
    assert clarify_res.route_trace == ["intent_router", "clarification_node"]
    print(f"==> [Ticket 4 Clarification PASS] trace={clarify_res.route_trace}")

    # 2. Live Groq + Wave 1 News search
    news_res = await _invoke_with_429_cooldown(
        runtime,
        actor=actor,
        session_id="eval-news",
        user_message="Tìm tin AI News mới nhất bằng search_ai_news rồi tóm tắt giúp tôi.",
    )
    assert "search_ai_news" in news_res.tool_calls or "rag_search_knowledge" in news_res.tool_calls
    print(f"==> [Ticket 6 News PASS] tools={news_res.tool_calls} evidence={len(news_res.evidence)}")

    # 3. Live Groq + Wave 1 Jobs bookmark mutation
    job_res = await _invoke_with_429_cooldown(
        runtime,
        actor=actor,
        session_id="eval-jobs",
        user_message=(
            "Hãy gọi search_jobs để tìm job OmniAI Labs, sau đó gọi bookmark_job với posting_id "
            "của job đó để lưu lại giúp tôi."
        ),
    )
    assert "bookmark_job" in job_res.tool_calls, f"Expected bookmark_job, got {job_res.tool_calls}"
    assert job_id in jobs_port.saved_ids
    print(f"==> [Ticket 7 Bookmark PASS] tools={job_res.tool_calls} saved={jobs_port.saved_ids}")

    # 4. CRAG rag_empty -> query_rewrite -> tavily_fallback
    crag_res = await _invoke_with_429_cooldown(
        runtime,
        actor=actor,
        session_id="eval-crag",
        user_message=(
            "Hãy gọi rag_search_knowledge tìm 'Anthropic Model Context Protocol MCP' trong news."
        ),
    )
    assert "query_rewrite" in crag_res.route_trace
    assert "tavily_fallback" in crag_res.route_trace
    print(f"==> [Ticket 5 CRAG Tavily PASS] trace={crag_res.route_trace}")

    # 5. Private Email blocks Tavily + TRACE-03 redacts email payload
    priv_res = await _invoke_with_429_cooldown(
        runtime,
        actor=actor,
        session_id="eval-private",
        user_message="Tìm email CONFIDENTIAL_PASSCODE_991 trong hộp thư Gmail của tôi.",
    )
    assert "tavily_fallback" not in priv_res.route_trace
    email_tools = {
        t.name: t for t in build_email_read_tools(email_port=email_port, actor=actor, tracer=tracer)
    }
    await email_tools["search_emails"].ainvoke({"query": "Interview", "limit": 5})
    email_spans = [ev for ev in sink.events if ev.name == "tool.search_emails"]
    assert email_spans
    assert "CONFIDENTIAL_PASSCODE_991" not in repr(email_spans[-1])
    print(
        f"==> [TRACE-03 Privacy PASS] spans={len(sink.events)} "
        f"langsmith_cloud={tracer.is_cloud_export_enabled} project={tracer.project}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_verification()))
