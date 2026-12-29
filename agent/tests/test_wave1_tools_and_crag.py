"""TDD tests for Tickets 5, 6, 7: Wave 1 tools, Tavily search, and CRAG components."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from agent.contracts.actor import AgentActor
from agent.contracts.rag import ChatModelResponse, RagFilters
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
from agent.rag.index import InMemoryChunkStore, RagIndexer
from agent.rag.ingestion import build_email_document, build_news_document
from agent.rag.intent import IntentRouter
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort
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

    # Deep OmniBriefQueryEngine grades noisy chunks, reranks deterministically, and rewrites once
    qe_store = InMemoryChunkStore()
    qe_embedder = FakeSemanticEmbeddingPort()
    qe_indexer = RagIndexer(chunk_store=qe_store, embedding_port=qe_embedder)
    qe_actor = _make_actor()
    good_id = uuid4()
    noisy_id = uuid4()
    good_doc = build_news_document(
        owner_id=qe_actor.user_id,
        article_id=good_id,
        title="DeepSeek MoE Architecture",
        canonical_url="https://ai.example.com/deepseek",
        summary="DeepSeek MoE routing.",
        raw_content="DeepSeek uses sparse Mixture of Experts routing for low-cost inference.",
        source_name="AI Blog",
        source_type="rss",
    )
    noisy_doc = build_news_document(
        owner_id=qe_actor.user_id,
        article_id=noisy_id,
        title="Weekend Coffee Recipe",
        canonical_url="https://ai.example.com/coffee",
        summary="Pour-over coffee guide.",
        raw_content="Pour-over coffee brewing guide with water temperature 92C.",
        source_name="Lifestyle",
        source_type="rss",
    )
    await qe_indexer.upsert_document(good_doc)
    await qe_indexer.upsert_document(noisy_doc)

    # 1. Deterministic grade & rerank drops noisy chunk and preserves provenance
    det_engine = OmniBriefQueryEngine(chunk_store=qe_store, embedding_port=qe_embedder)
    ranked = await det_engine.query(
        actor=qe_actor,
        query="DeepSeek MoE routing inference",
        filters=RagFilters(domains=("news",)),
        top_k=5,
    )
    assert ranked.status == "ok"
    assert ranked.evidence
    assert ranked.evidence[0].source_id == good_id
    assert ranked.evidence[0].content_hash == good_doc.content_hash
    assert all(ev.source_id != noisy_id for ev in ranked.evidence)

    # 2. Metadata-only query bypasses lexical grading & rewriting
    meta_only = await det_engine.query(
        actor=qe_actor,
        query="",
        filters=RagFilters(domains=("news",), source_ids=(noisy_id,)),
        top_k=5,
    )
    assert meta_only.status == "ok"
    assert meta_only.rewritten_query is None
    assert [ev.source_id for ev in meta_only.evidence] == [noisy_id]

    # 3. Empty retrieval triggers deterministic rewrite when no chat_model is provided
    # ("speculative decoding" maps to orthogonal vector dim 1 in FakeSemanticEmbeddingPort)
    det_empty = await det_engine.query(
        actor=qe_actor,
        query="speculative decoding latency xyz",
        filters=RagFilters(domains=("news",)),
        top_k=5,
    )
    assert det_empty.rag_empty is True
    assert det_empty.rewritten_query is not None
    assert det_empty.rewritten_query != "speculative decoding latency xyz"

    # 4. Option A: LLM rewrite runs on empty public retrieval
    class _RewriteModel:
        def __init__(self, output: str = "", should_fail: bool = False) -> None:
            self.calls: list[str] = []
            self._output = output
            self._should_fail = should_fail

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
            _ = (tools, temperature)
            self.calls.append(str(messages[-1]["content"]))
            if self._should_fail:
                raise RuntimeError("LLM timeout")
            return ChatModelResponse(content=self._output, model="fake-llm")

    rewrite_llm = _RewriteModel(output="DeepSeek sparse Mixture of Experts routing")
    llm_engine = OmniBriefQueryEngine(
        chunk_store=qe_store,
        embedding_port=qe_embedder,
        chat_model=rewrite_llm,
        is_cloud_llm=True,
        allow_cloud_for_email=False,
        allow_cloud_for_cv=False,
    )
    llm_hit = await llm_engine.query(
        actor=qe_actor,
        query="speculative decoding unmatched phrase",
        filters=RagFilters(domains=("news",)),
        top_k=3,
    )
    assert len(rewrite_llm.calls) == 1
    assert llm_hit.rewritten_query == "DeepSeek sparse Mixture of Experts routing"
    assert llm_hit.rag_empty is False
    assert llm_hit.evidence[0].source_id == good_id

    # 5. Cloud LLM rewrite is strictly blocked for private Email/CV domains when flag is False
    email_doc = build_email_document(
        owner_id=qe_actor.user_id,
        email_id=uuid4(),
        thread_id="t-priv-rw",
        from_name="HR",
        from_email="hr@secret.example",
        subject="Confidential Offer",
        body_clean="Private compensation details.",
        tray="needs_reply",
        received_at=datetime(2026, 12, 13, 10, 0, tzinfo=UTC),
    )
    assert email_doc is not None
    await qe_indexer.upsert_document(email_doc)
    priv_res = await llm_engine.query(
        actor=qe_actor,
        query="speculative decoding private email",
        filters=RagFilters(domains=("email",)),
        top_k=3,
    )
    assert len(rewrite_llm.calls) == 1  # NOT called again for private email!
    assert priv_res.rewritten_query is not None  # fell back to deterministic rewrite

    # 6. LLM rewrite exception falls back gracefully to deterministic rewrite
    failing_llm = _RewriteModel(should_fail=True)
    fallback_engine = OmniBriefQueryEngine(
        chunk_store=qe_store,
        embedding_port=qe_embedder,
        chat_model=failing_llm,
    )
    fallback_res = await fallback_engine.query(
        actor=qe_actor,
        query="speculative decoding failing rewrite",
        filters=RagFilters(domains=("news",)),
        top_k=3,
    )
    assert len(failing_llm.calls) == 1
    assert fallback_res.rewritten_query is not None
    assert "speculative decoding failing rewrite" in fallback_res.rewritten_query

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
