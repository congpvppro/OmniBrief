"""In-process adapters wiring `agent/` contracts to OmniBrief module public facades."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Literal, cast
from urllib.parse import urlsplit
from uuid import UUID

from agent.config import AgentSettings
from agent.contracts.actor import AgentActor
from agent.contracts.rag import ChunkStorePort
from agent.contracts.tools import (
    EmailItem,
    EmailReadPort,
    EmailThreadItem,
    JobDetailItem,
    JobItem,
    JobsPort,
    NewsArticleFull,
    NewsArticleItem,
    NewsPort,
    TrendingRepoItem,
)
from agent.models.embedding import OpenAICompatibleEmbeddingAdapter
from agent.models.llm import create_chat_model
from agent.observability.tracing import LangSmithTracer
from agent.rag.index import InMemoryChunkStore, PostgresPgVectorChunkStore
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.rag.retriever import HybridRagRetriever
from agent.tools.search.web_search import HttpTavilyClient
from agent.workflows.graph import AssistantRuntime
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.actor import ActorContext
from app.modules.chat.domain import ChatStreamEvent
from app.modules.email.public import EmailFacade, EmailSummaryDTO
from app.modules.jobs.public import (
    JobPostingNotFoundError,
    JobPostingSummaryDTO,
    JobsFacade,
    RoleCategory,
    WorkMode,
)
from app.modules.news.public import NewsFacade

_VALID_ROLES = frozenset(
    {
        "ai_ml",
        "backend",
        "fullstack",
        "frontend",
        "data",
        "devops_cloud",
        "mobile",
        "security",
        "product_design",
        "other",
    }
)
_VALID_MODES = frozenset({"remote", "hybrid", "onsite", "unknown"})


def _actor_for_owner(owner_id: UUID, owner_email: str) -> ActorContext:
    return ActorContext(user_id=owner_id, email=owner_email, auth_mode="cookie")


def _normalize_url_key(raw: str) -> str:
    parts = urlsplit(raw.strip())
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}"


class FacadeNewsPort(NewsPort):
    """Bridges `agent.contracts.tools.NewsPort` to `NewsFacade` (`ARC-04`)."""

    def __init__(self, facade: NewsFacade, *, owner_email: str) -> None:
        self._facade = facade
        self._owner_email = owner_email

    async def search_news(
        self, *, owner_id: UUID, query: str, limit: int = 10
    ) -> list[NewsArticleItem]:
        rows = await self._facade.search_news(
            actor=_actor_for_owner(owner_id, self._owner_email),
            query=query,
            limit=limit,
        )
        return [
            NewsArticleItem(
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
            )
            for item in rows
        ]

    async def get_article_detail(
        self, *, owner_id: UUID, article_id: UUID
    ) -> NewsArticleFull | None:
        detail = await self._facade.get_article_detail(
            actor=_actor_for_owner(owner_id, self._owner_email),
            article_id=article_id,
        )
        if detail is None:
            return None
        return NewsArticleFull(
            id=detail.id,
            title=detail.title,
            source_name=detail.source_name,
            source_type=detail.source_type,
            summary=detail.summary,
            canonical_url=detail.canonical_url,
            tags=detail.tags,
            importance_score=detail.importance_score,
            signal_heat_count=detail.signal_heat_count,
            published_at=detail.published_at,
            long_summary=detail.long_summary,
            raw_content=detail.raw_content,
        )

    async def list_trending_repos(
        self, *, owner_id: UUID, limit: int = 10
    ) -> list[TrendingRepoItem]:
        repos = await self._facade.list_trending_repos(
            actor=_actor_for_owner(owner_id, self._owner_email),
            limit=limit,
        )
        return [
            TrendingRepoItem(
                id=repo.id,
                title=repo.title,
                canonical_url=repo.canonical_url,
                summary=repo.summary,
                tags=repo.tags,
                importance_score=repo.importance_score,
                published_at=repo.published_at,
                repo_full_name=repo.repo_full_name,
                language=repo.language,
                stars=repo.stars,
                stars_today=repo.stars_today,
                forks=repo.forks,
            )
            for repo in repos
        ]


def _to_email_item(item: EmailSummaryDTO) -> EmailItem:
    return EmailItem(
        id=item.id,
        gmail_message_id=item.gmail_message_id,
        thread_id=item.thread_id,
        from_name=item.from_name,
        from_email=item.from_email,
        from_domain=item.from_domain,
        subject=item.subject,
        snippet=item.snippet,
        body_clean=item.body_clean,
        received_at=item.received_at,
        is_read=item.is_read,
        tray=item.tray,
        topic=item.topic,
        urgency=item.urgency,
        is_handled=item.is_handled,
    )


def _to_job_item(item: JobPostingSummaryDTO) -> JobItem:
    return JobItem(
        id=item.id,
        primary_board=item.primary_board,
        apply_url=item.apply_url,
        title=item.title,
        company=item.company,
        location_raw=item.location_raw,
        role_category=item.role_category,
        work_mode=item.work_mode,
        seniority=item.seniority,
        employment_type=item.employment_type,
        salary_min=item.salary_min,
        salary_max=item.salary_max,
        salary_currency=item.salary_currency,
        salary_raw=item.salary_raw,
        skills=item.skills,
        status=item.status,
        is_expired=item.is_expired,
        expires_at=item.expires_at,
        posted_at=item.posted_at,
    )


class FacadeEmailReadPort(EmailReadPort):
    """Bridges `agent.contracts.tools.EmailReadPort` to `EmailFacade` (`ARC-04`)."""

    def __init__(self, facade: EmailFacade, *, owner_email: str) -> None:
        self._facade = facade
        self._owner_email = owner_email

    async def search_emails(
        self,
        *,
        owner_id: UUID,
        query: str,
        limit: int = 10,
        include_spam: bool = False,
    ) -> list[EmailItem]:
        rows = await self._facade.search_emails(
            actor=_actor_for_owner(owner_id, self._owner_email),
            query=query,
            limit=max(limit * 4, 50),
        )
        filtered = rows if include_spam else [r for r in rows if r.tray != "spam"]
        return [_to_email_item(item) for item in filtered[:limit]]

    async def get_email_thread(self, *, owner_id: UUID, thread_id: str) -> EmailThreadItem | None:
        thread = await self._facade.get_email_thread(
            actor=_actor_for_owner(owner_id, self._owner_email),
            thread_id=thread_id,
        )
        if thread is None:
            return None
        return EmailThreadItem(
            thread_id=thread.thread_id,
            messages=tuple(_to_email_item(item) for item in thread.messages),
        )


class FacadeJobsPort(JobsPort):
    """Bridges `agent.contracts.tools.JobsPort` to `JobsFacade` (`ARC-04`)."""

    def __init__(self, facade: JobsFacade, *, owner_email: str) -> None:
        self._facade = facade
        self._owner_email = owner_email

    async def search_jobs(
        self,
        *,
        owner_id: UUID,
        query: str = "",
        role_category: str | None = None,
        work_mode: str | None = None,
        limit: int = 10,
    ) -> list[JobItem]:
        typed_role = cast(
            RoleCategory | None,
            role_category if role_category in _VALID_ROLES else None,
        )
        typed_mode = cast(
            WorkMode | None,
            work_mode if work_mode in _VALID_MODES else None,
        )
        rows = await self._facade.search_jobs(
            actor=_actor_for_owner(owner_id, self._owner_email),
            query=query,
            role_category=typed_role,
            work_mode=typed_mode,
            limit=limit,
        )
        return [_to_job_item(item) for item in rows]

    async def get_job_detail(self, *, owner_id: UUID, posting_id: UUID) -> JobDetailItem | None:
        detail = await self._facade.get_job_detail(
            actor=_actor_for_owner(owner_id, self._owner_email),
            posting_id=posting_id,
        )
        if detail is None:
            return None
        return JobDetailItem(
            id=detail.id,
            primary_board=detail.primary_board,
            apply_url=detail.apply_url,
            title=detail.title,
            company=detail.company,
            location_raw=detail.location_raw,
            role_category=detail.role_category,
            work_mode=detail.work_mode,
            seniority=detail.seniority,
            employment_type=detail.employment_type,
            salary_min=detail.salary_min,
            salary_max=detail.salary_max,
            salary_currency=detail.salary_currency,
            salary_raw=detail.salary_raw,
            skills=detail.skills,
            status=detail.status,
            is_expired=detail.is_expired,
            expires_at=detail.expires_at,
            posted_at=detail.posted_at,
            description_clean=detail.description_clean,
            seen_sources=detail.seen_sources,
        )

    async def get_job_by_url(self, *, owner_id: UUID, apply_url: str) -> JobDetailItem | None:
        target = _normalize_url_key(apply_url)
        rows = await self._facade.search_jobs(
            actor=_actor_for_owner(owner_id, self._owner_email),
            query="",
            limit=100,
        )
        for row in rows:
            if _normalize_url_key(row.apply_url) == target or apply_url.strip() in row.apply_url:
                return await self.get_job_detail(owner_id=owner_id, posting_id=row.id)
        return None

    async def bookmark_job(self, *, owner_id: UUID, posting_id: UUID) -> JobItem:
        try:
            updated = await self._facade.bookmark_job(
                actor=_actor_for_owner(owner_id, self._owner_email),
                posting_id=posting_id,
            )
        except JobPostingNotFoundError as exc:
            raise LookupError("Job posting not found.") from exc
        return _to_job_item(updated)


class InProcessChatAgentRunner:
    """`ChatAgentRunner` executing the separated `agent.workflows.graph.AssistantRuntime`."""

    def __init__(self, *, runtime: AssistantRuntime) -> None:
        self._runtime = runtime

    async def stream_turn(
        self,
        *,
        actor: ActorContext,
        session_id: UUID,
        user_message: str,
    ) -> AsyncIterator[ChatStreamEvent]:
        auth_mode: Literal["cookie", "dev_auto_login"] = actor.auth_mode
        agent_actor = AgentActor(
            user_id=actor.user_id,
            email=actor.email,
            auth_mode=auth_mode,
            tenant_id=actor.tenant_id,
        )
        async for ev in self._runtime.astream_turn(
            actor=agent_actor,
            session_id=str(session_id),
            user_message=user_message,
        ):
            yield ChatStreamEvent(
                kind=ev.kind,
                data=dict(ev.data),
            )


def build_inprocess_chat_runner(
    *,
    owner_email: str,
    news_facade: NewsFacade,
    email_facade: EmailFacade,
    jobs_facade: JobsFacade,
    async_engine: AsyncEngine | None = None,
    agent_settings: AgentSettings | None = None,
    checkpointer: Any = None,
) -> InProcessChatAgentRunner:
    """Construct the in-process Phase 4 `AssistantRuntime` wired via `contracts/` ports."""
    resolved_settings = agent_settings if agent_settings is not None else AgentSettings()
    chunk_store: ChunkStorePort = (
        PostgresPgVectorChunkStore(engine=async_engine)
        if async_engine is not None
        else InMemoryChunkStore()
    )
    embedder = OpenAICompatibleEmbeddingAdapter(settings=resolved_settings)
    tracer = LangSmithTracer(settings=resolved_settings)
    query_engine = OmniBriefQueryEngine(
        retriever=HybridRagRetriever(chunk_store=chunk_store, embedding_port=embedder),
        tracer=tracer,
        max_top_k=resolved_settings.max_rag_top_k,
    )
    runtime = AssistantRuntime(
        settings=resolved_settings,
        chat_model=create_chat_model(resolved_settings),
        query_engine=query_engine,
        news_port=FacadeNewsPort(news_facade, owner_email=owner_email),
        email_port=FacadeEmailReadPort(email_facade, owner_email=owner_email),
        jobs_port=FacadeJobsPort(jobs_facade, owner_email=owner_email),
        web_search_port=HttpTavilyClient(settings=resolved_settings),
        tracer=tracer,
        checkpointer=checkpointer,
    )
    return InProcessChatAgentRunner(runtime=runtime)
