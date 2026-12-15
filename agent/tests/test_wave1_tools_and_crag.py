"""TDD tests for Tickets 5, 6, 7: Wave 1 tools, Tavily search, and CRAG components."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from agent.contracts.actor import AgentActor
from agent.contracts.rag import EvidenceReference, compute_content_hash
from agent.contracts.tools import (
    EmailItem,
    EmailThreadItem,
    JobDetailItem,
    JobItem,
    NewsArticleFull,
    NewsArticleItem,
    TrendingRepoItem,
    WebSearchHit,
)
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer
from agent.rag.document_grader import DocumentGrader
from agent.rag.intent import IntentRouter
from agent.rag.query_rewriter import QueryRewriter
from agent.rag.reranker import EvidenceReranker
from agent.tools.email import build_email_read_tools
from agent.tools.jobs import build_jobs_tools
from agent.tools.news import build_news_tools
from agent.tools.search.web_search import build_tavily_web_search_tool


def _make_actor() -> AgentActor:
    return AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )


class _FakeNewsPort:
    def __init__(self, article_id: UUID) -> None:
        self.article_id = article_id
        self.now = datetime(2026, 12, 14, 8, 0, tzinfo=UTC)

    async def search_news(
        self, *, owner_id: UUID, query: str, limit: int = 10
    ) -> list[NewsArticleItem]:
        _ = (owner_id, limit)
        if "empty" in query.lower():
            return []
        return [
            NewsArticleItem(
                id=self.article_id,
                title="LangGraph 1.3 Agentic Workflows",
                source_name="AI Lab",
                source_type="rss",
                summary="Giới thiệu nâng cấp StateGraph và checkpoint bền vững.",
                canonical_url="https://ai.example.com/langgraph-13",
                tags=("langgraph", "agents"),
                importance_score=9,
                signal_heat_count=3,
                published_at=self.now,
            )
        ]

    async def get_article_detail(
        self, *, owner_id: UUID, article_id: UUID
    ) -> NewsArticleFull | None:
        _ = owner_id
        if article_id != self.article_id:
            return None
        return NewsArticleFull(
            id=self.article_id,
            title="LangGraph 1.3 Agentic Workflows",
            source_name="AI Lab",
            source_type="rss",
            summary="Tóm tắt ngắn.",
            canonical_url="https://ai.example.com/langgraph-13",
            tags=("langgraph", "agents"),
            importance_score=9,
            signal_heat_count=3,
            published_at=self.now,
            long_summary="- Chi tiết kiến trúc StateGraph.",
            raw_content="Full technical article discussing PostgresSaver and HITL interrupts.",
        )

    async def list_trending_repos(
        self, *, owner_id: UUID, limit: int = 10
    ) -> list[TrendingRepoItem]:
        _ = (owner_id, limit)
        return [
            TrendingRepoItem(
                id=uuid4(),
                title="Echo-tl/my_agentic_rag",
                canonical_url="https://github.com/Echo-tl/my_agentic_rag",
                summary="Modular agentic RAG reference architecture.",
                tags=("rag", "langgraph"),
                importance_score=8,
                published_at=self.now,
                repo_full_name="Echo-tl/my_agentic_rag",
                language="Python",
                stars=1250,
                stars_today=120,
                forks=190,
            )
        ]


class _FakeEmailReadPort:
    def __init__(self, email_id: UUID) -> None:
        self.email_id = email_id
        self.now = datetime(2026, 12, 14, 9, 0, tzinfo=UTC)

    async def search_emails(
        self,
        *,
        owner_id: UUID,
        query: str,
        limit: int = 10,
        include_spam: bool = False,
    ) -> list[EmailItem]:
        _ = (owner_id, query, limit)
        items = [
            EmailItem(
                id=self.email_id,
                gmail_message_id="msg-1",
                thread_id="thread-recruiter-99",
                from_name="Linh HR",
                from_email="linh@techcorp.ai",
                from_domain="techcorp.ai",
                subject="Interview Invitation — AI Engineer",
                snippet="Confirm slot before Friday 17:00 ICT.",
                body_clean="Hi Owner, please confirm interview slot before Friday 17:00 ICT.",
                received_at=self.now,
                is_read=False,
                tray="needs_reply",
                topic="career",
                urgency=5,
                is_handled=False,
            ),
            EmailItem(
                id=uuid4(),
                gmail_message_id="msg-spam",
                thread_id="thread-spam-1",
                from_name="Spam Bot",
                from_email="spam@bad.invalid",
                from_domain="bad.invalid",
                subject="Free Prize",
                snippet="Spam offer",
                body_clean="Spam content",
                received_at=self.now,
                is_read=False,
                tray="spam",
                topic="general",
                urgency=1,
                is_handled=False,
            ),
        ]
        if include_spam:
            return items
        return [item for item in items if item.tray != "spam"]

    async def get_email_thread(self, *, owner_id: UUID, thread_id: str) -> EmailThreadItem | None:
        _ = owner_id
        if thread_id != "thread-recruiter-99":
            return None
        return EmailThreadItem(
            thread_id=thread_id,
            messages=(
                EmailItem(
                    id=self.email_id,
                    gmail_message_id="msg-1",
                    thread_id=thread_id,
                    from_name="Linh HR",
                    from_email="linh@techcorp.ai",
                    from_domain="techcorp.ai",
                    subject="Interview Invitation — AI Engineer",
                    snippet="Confirm slot before Friday 17:00 ICT.",
                    body_clean="Hi Owner, please confirm interview slot before Friday 17:00 ICT.",
                    received_at=self.now,
                    is_read=False,
                    tray="needs_reply",
                    topic="career",
                    urgency=5,
                    is_handled=False,
                ),
            ),
        )


class _FakeJobsPort:
    def __init__(self, job_id: UUID) -> None:
        self.job_id = job_id
        self.status = "new"
        self.now = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)

    async def search_jobs(
        self,
        *,
        owner_id: UUID,
        query: str = "",
        role_category: str | None = None,
        work_mode: str | None = None,
        limit: int = 10,
    ) -> list[JobItem]:
        _ = (owner_id, query, role_category, limit)
        if work_mode == "onsite":
            return []
        return [
            JobItem(
                id=self.job_id,
                primary_board="linkedin",
                apply_url="https://jobs.example.com/ai-agent-99",
                title="AI Agent Engineer",
                company="OmniLabs",
                location_raw="Remote (Vietnam)",
                role_category="ai_ml",
                work_mode="remote",
                seniority="senior",
                employment_type="full_time",
                salary_min=3000,
                salary_max=4500,
                salary_currency="USD",
                salary_raw="$3,000 - $4,500",
                skills=("python", "langgraph", "pgvector"),
                status=self.status,
                is_expired=False,
                posted_at=self.now,
            )
        ]

    async def get_job_detail(self, *, owner_id: UUID, posting_id: UUID) -> JobDetailItem | None:
        _ = owner_id
        if posting_id != self.job_id:
            return None
        return JobDetailItem(
            id=self.job_id,
            primary_board="linkedin",
            apply_url="https://jobs.example.com/ai-agent-99",
            title="AI Agent Engineer",
            company="OmniLabs",
            location_raw="Remote (Vietnam)",
            role_category="ai_ml",
            work_mode="remote",
            seniority="senior",
            employment_type="full_time",
            salary_min=3000,
            salary_max=4500,
            salary_currency="USD",
            salary_raw="$3,000 - $4,500",
            skills=("python", "langgraph", "pgvector"),
            status=self.status,
            is_expired=False,
            posted_at=self.now,
            description_clean="Build LangGraph + LlamaIndex systems.",
        )

    async def get_job_by_url(self, *, owner_id: UUID, apply_url: str) -> JobDetailItem | None:
        if "ai-agent-99" in apply_url:
            return await self.get_job_detail(owner_id=owner_id, posting_id=self.job_id)
        return None

    async def bookmark_job(self, *, owner_id: UUID, posting_id: UUID) -> JobItem:
        _ = owner_id
        if posting_id != self.job_id:
            raise LookupError("Job not found")
        self.status = "saved"
        return (await self.search_jobs(owner_id=owner_id))[0]


class _FakeWebSearchPort:
    def __init__(self) -> None:
        self.calls: list[str] = []

    @property
    def is_configured(self) -> bool:
        return True

    async def search(self, *, query: str, max_results: int = 5) -> list[WebSearchHit]:
        _ = max_results
        self.calls.append(query)
        return [
            WebSearchHit(
                title="Public AI News Update",
                url="https://tavily-source.example.com/ai-update",
                content="Latest public AI model announcement.",
                score=0.91,
            )
        ]


async def test_wave1_news_email_jobs_tools_and_redaction() -> None:
    actor = _make_actor()
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(sink=sink)

    article_id = uuid4()
    email_id = uuid4()
    job_id = uuid4()

    news_tools = {
        t.name: t
        for t in build_news_tools(news_port=_FakeNewsPort(article_id), actor=actor, tracer=tracer)
    }
    assert set(news_tools) == {"search_ai_news", "get_article_detail", "list_trending_repos"}

    news_out = json.loads(await news_tools["search_ai_news"].ainvoke({"query": "LangGraph"}))
    assert news_out["status"] == "ok"
    assert news_out["articles"][0]["id"] == str(article_id)

    detail_out = json.loads(
        await news_tools["get_article_detail"].ainvoke({"article_id": str(article_id)})
    )
    assert "PostgresSaver" in detail_out["article"]["raw_content"]

    repos_out = json.loads(await news_tools["list_trending_repos"].ainvoke({"limit": 5}))
    assert repos_out["repos"][0]["repo_full_name"] == "Echo-tl/my_agentic_rag"

    # Extra fields rejected per TOOL-02
    with pytest.raises(ValidationError):
        news_tools["search_ai_news"].args_schema.model_validate(  # type: ignore[union-attr]
            {"query": "ok", "unexpected": True}
        )

    # Email read tools exclude spam by default & redact TRACE-03
    email_tools = {
        t.name: t
        for t in build_email_read_tools(
            email_port=_FakeEmailReadPort(email_id), actor=actor, tracer=tracer
        )
    }
    assert set(email_tools) == {"search_emails", "get_email_thread"}

    email_out = json.loads(await email_tools["search_emails"].ainvoke({"query": "interview"}))
    assert len(email_out["emails"]) == 1
    assert email_out["emails"][0]["tray"] == "needs_reply"

    thread_out = json.loads(
        await email_tools["get_email_thread"].ainvoke({"thread_id": "thread-recruiter-99"})
    )
    assert thread_out["thread"]["thread_id"] == "thread-recruiter-99"
    assert "Friday 17:00" in thread_out["thread"]["messages"][0]["body_clean"]

    email_spans = [ev for ev in sink.events if "email" in ev.name]
    assert len(email_spans) == 2
    assert "Friday 17:00" not in repr(email_spans)
    assert "linh@techcorp.ai" not in repr(email_spans)

    # Jobs tools including URL lookup and bookmark_job -> saved
    jobs_port = _FakeJobsPort(job_id)
    jobs_tools = {
        t.name: t for t in build_jobs_tools(jobs_port=jobs_port, actor=actor, tracer=tracer)
    }
    assert set(jobs_tools) == {"search_jobs", "get_job_detail", "bookmark_job"}

    jobs_out = json.loads(
        await jobs_tools["search_jobs"].ainvoke({"query": "Agent", "work_mode": "remote"})
    )
    assert jobs_out["jobs"][0]["status"] == "new"

    by_url = json.loads(
        await jobs_tools["get_job_detail"].ainvoke(
            {"apply_url": "https://jobs.example.com/ai-agent-99"}
        )
    )
    assert by_url["job"]["id"] == str(job_id)

    bookmarked = json.loads(await jobs_tools["bookmark_job"].ainvoke({"posting_id": str(job_id)}))
    assert bookmarked["status"] == "ok"
    assert bookmarked["job"]["status"] == "saved"
    assert jobs_port.status == "saved"


async def test_crag_components_intent_grader_reranker_rewriter_and_tavily_guard() -> None:
    router = IntentRouter()
    news_intent = await router.classify("Tin AI mới nhất về LangGraph là gì?")
    assert "news" in news_intent.domains
    assert news_intent.is_private is False
    assert news_intent.needs_clarification is False

    email_intent = await router.classify("Check email từ recruiter về hạn phỏng vấn")
    assert "email" in email_intent.domains
    assert email_intent.is_private is True

    ambiguous = await router.classify("giúp tôi")
    assert ambiguous.needs_clarification is True

    # DocumentGrader drops noisy chunks & EvidenceReranker prioritizes lexical + score overlap
    good_ref = EvidenceReference(
        domain="news",
        source_id=uuid4(),
        title="DeepSeek MoE Architecture",
        locator="chunk:0",
        content_hash=compute_content_hash("DeepSeek MoE routing"),
        canonical_url="https://ai.example.com/deepseek",
        score=0.72,
        excerpt="DeepSeek uses sparse Mixture of Experts routing for low-cost inference.",
    )
    noisy_ref = EvidenceReference(
        domain="news",
        source_id=uuid4(),
        title="Weekend Coffee Recipe",
        locator="chunk:1",
        content_hash=compute_content_hash("Coffee beans"),
        canonical_url="https://ai.example.com/coffee",
        score=0.49,
        excerpt="Pour-over coffee brewing guide with water temperature 92C.",
    )
    grader = DocumentGrader()
    graded = await grader.grade(
        query="DeepSeek MoE routing inference",
        candidates=[noisy_ref, good_ref],
    )
    assert [item.source_id for item in graded] == [good_ref.source_id]

    reranked = EvidenceReranker().rerank(
        query="DeepSeek MoE inference",
        candidates=[noisy_ref, good_ref],
        top_k=2,
    )
    assert reranked[0].source_id == good_ref.source_id
    assert reranked[0].content_hash == good_ref.content_hash

    rewriter = QueryRewriter()
    rewritten = await rewriter.rewrite(
        original_query="DeepSeek MoE",
        attempted_queries=["DeepSeek MoE"],
    )
    assert rewritten != "DeepSeek MoE"
    assert len(rewritten) > 0

    # Tavily web search tool enforces privacy block & public lookup
    actor = _make_actor()
    web_port = _FakeWebSearchPort()
    sink = InMemoryTraceSink()
    private_tavily = build_tavily_web_search_tool(
        web_search=web_port,
        actor=actor,
        is_private=True,
        tracer=LangSmithTracer(sink=sink),
    )
    blocked = json.loads(await private_tavily.ainvoke({"query": "private email deadline"}))
    assert blocked["status"] == "blocked_private"
    assert web_port.calls == []

    public_tavily = build_tavily_web_search_tool(
        web_search=web_port,
        actor=actor,
        is_private=False,
        tracer=LangSmithTracer(sink=sink),
    )
    ok_web = json.loads(await public_tavily.ainvoke({"query": "latest AI benchmark 2026"}))
    assert ok_web["status"] == "ok"
    assert ok_web["hits"][0]["url"] == "https://tavily-source.example.com/ai-update"
