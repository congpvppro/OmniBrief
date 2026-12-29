"""Wave 1 AI News LangGraph tools (`search_ai_news`, `get_article_detail`, `list_trending_repos`)."""  # noqa: E501

from __future__ import annotations

import json
from datetime import UTC

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from agent.contracts.actor import AgentActor
from agent.contracts.rag import compute_content_hash
from agent.contracts.tools import NewsPort
from agent.observability.tracing import LangSmithTracer
from agent.tools.common import (
    check_actor_valid,
    error_tool_json,
    parse_uuid_or_none,
    to_evidence_dict,
    unauthorized_tool_json,
)


class SearchAiNewsInput(BaseModel):
    """Input schema for searching AI News Articles."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        default="",
        max_length=300,
        description="Topic or keyword query (may be empty to list recent Articles).",
    )
    limit: int = Field(default=5, ge=1, le=20, description="Max Articles to return.")


class GetArticleDetailInput(BaseModel):
    """Input schema for retrieving full content of one AI News Article."""

    model_config = ConfigDict(extra="forbid")

    article_id: str = Field(min_length=1, max_length=64, description="UUID of the Article.")


class ListTrendingReposInput(BaseModel):
    """Input schema for listing curated GitHub Trending repositories."""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=10, ge=1, le=20, description="Max repositories to return.")


def build_news_tools(
    *,
    news_port: NewsPort,
    actor: AgentActor,
    tracer: LangSmithTracer | None = None,
) -> list[StructuredTool]:
    """Build actor-bound read-only tools for AI News."""
    active_tracer = tracer or LangSmithTracer()

    async def _search_ai_news(query: str = "", limit: int = 5) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        async with active_tracer.trace_span(
            name="tool.search_ai_news",
            run_type="tool",
            inputs={"tool_name": "search_ai_news", "query": query, "limit": limit},
            domain_hint="news",
        ) as span:
            try:
                items = await news_port.search_news(
                    owner_id=actor.user_id, query=query.strip(), limit=max(1, min(limit, 20))
                )
            except Exception as exc:
                span.set_error(type(exc).__name__)
                return error_tool_json("Failed to search AI News.")

            payload = {
                "status": "ok" if items else "empty",
                "articles": [
                    {
                        "id": str(item.id),
                        "title": item.title,
                        "source_name": item.source_name,
                        "source_type": item.source_type,
                        "summary": item.summary,
                        "canonical_url": item.canonical_url,
                        "tags": list(item.tags),
                        "importance_score": item.importance_score,
                        "signal_heat_count": item.signal_heat_count,
                        "published_at": item.published_at.astimezone(UTC).isoformat(),
                    }
                    for item in items
                ],
                "evidence": [
                    to_evidence_dict(
                        domain="news",
                        source_id=str(item.id),
                        title=item.title,
                        locator="summary",
                        content_hash=compute_content_hash(f"{item.title}\n{item.summary}"),
                        canonical_url=item.canonical_url,
                        score=min(1.0, item.importance_score / 10.0),
                        excerpt=item.summary,
                        published_at=item.published_at.astimezone(UTC).isoformat(),
                    )
                    for item in items
                ],
            }
            span.set_outputs({"status": payload["status"], "hit_count": len(items)})
            return json.dumps(payload, ensure_ascii=False)

    async def _get_article_detail(article_id: str) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        parsed_id = parse_uuid_or_none(article_id)
        if parsed_id is None:
            return error_tool_json("Invalid Article UUID.")
        async with active_tracer.trace_span(
            name="tool.get_article_detail",
            run_type="tool",
            inputs={"tool_name": "get_article_detail", "source_id": str(parsed_id)},
            domain_hint="news",
        ) as span:
            try:
                article = await news_port.get_article_detail(
                    owner_id=actor.user_id, article_id=parsed_id
                )
            except Exception as exc:
                span.set_error(type(exc).__name__)
                return error_tool_json("Failed to retrieve Article detail.")

            if article is None:
                span.set_outputs({"status": "empty"})
                return json.dumps({"status": "empty", "article": None, "evidence": []})

            excerpt = (article.raw_content or article.summary)[:800]
            content_hash = compute_content_hash(
                f"{article.title}\n\n{article.raw_content or article.summary}"
            )
            payload = {
                "status": "ok",
                "article": {
                    "id": str(article.id),
                    "title": article.title,
                    "source_name": article.source_name,
                    "canonical_url": article.canonical_url,
                    "summary": article.summary,
                    "long_summary": article.long_summary,
                    "raw_content": article.raw_content[:6000],
                    "tags": list(article.tags),
                    "published_at": article.published_at.astimezone(UTC).isoformat(),
                },
                "evidence": [
                    to_evidence_dict(
                        domain="news",
                        source_id=str(article.id),
                        title=article.title,
                        locator="article:full",
                        content_hash=content_hash,
                        canonical_url=article.canonical_url,
                        score=min(1.0, article.importance_score / 10.0),
                        excerpt=excerpt,
                        published_at=article.published_at.astimezone(UTC).isoformat(),
                    )
                ],
            }
            span.set_outputs({"status": "ok", "source_id": str(article.id)})
            return json.dumps(payload, ensure_ascii=False)

    async def _list_trending_repos(limit: int = 10) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        async with active_tracer.trace_span(
            name="tool.list_trending_repos",
            run_type="tool",
            inputs={"tool_name": "list_trending_repos", "limit": limit},
            domain_hint="news",
        ) as span:
            try:
                repos = await news_port.list_trending_repos(
                    owner_id=actor.user_id, limit=max(1, min(limit, 20))
                )
            except Exception as exc:
                span.set_error(type(exc).__name__)
                return error_tool_json("Failed to list trending repositories.")

            payload = {
                "status": "ok" if repos else "empty",
                "repos": [
                    {
                        "id": str(repo.id),
                        "title": repo.title,
                        "repo_full_name": repo.repo_full_name,
                        "canonical_url": repo.canonical_url,
                        "summary": repo.summary,
                        "language": repo.language,
                        "stars": repo.stars,
                        "stars_today": repo.stars_today,
                        "forks": repo.forks,
                        "published_at": repo.published_at.astimezone(UTC).isoformat(),
                    }
                    for repo in repos
                ],
                "evidence": [
                    to_evidence_dict(
                        domain="news",
                        source_id=str(repo.id),
                        title=repo.repo_full_name or repo.title,
                        locator="repo",
                        content_hash=compute_content_hash(f"{repo.title}\n{repo.summary}"),
                        canonical_url=repo.canonical_url,
                        score=min(1.0, repo.importance_score / 10.0),
                        excerpt=repo.summary,
                        published_at=repo.published_at.astimezone(UTC).isoformat(),
                    )
                    for repo in repos
                ],
            }
            span.set_outputs({"status": payload["status"], "hit_count": len(repos)})
            return json.dumps(payload, ensure_ascii=False)

    return [
        StructuredTool.from_function(
            coroutine=_search_ai_news,
            name="search_ai_news",
            description=(
                "List or browse recent curated AI News Articles (titles, short summaries, "
                "scores, IDs). For full text chain `get_article_detail`; for deep content "
                "lookups or cross-article synthesis use `rag_search_knowledge(domains=['news'])`."
            ),
            args_schema=SearchAiNewsInput,
            metadata={"risk_level": "read"},
        ),
        StructuredTool.from_function(
            coroutine=_get_article_detail,
            name="get_article_detail",
            description="Fetch full sanitized content and takeaways for a specific News Article.",
            args_schema=GetArticleDetailInput,
            metadata={"risk_level": "read"},
        ),
        StructuredTool.from_function(
            coroutine=_list_trending_repos,
            name="list_trending_repos",
            description="List curated GitHub Trending AI repositories collected in Daily Brief.",
            args_schema=ListTrendingReposInput,
            metadata={"risk_level": "read"},
        ),
    ]
