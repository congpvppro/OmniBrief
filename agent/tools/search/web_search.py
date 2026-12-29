"""Tavily public web search adapter and privacy-guarded LangGraph tool."""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

import httpx
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from agent.config import AgentSettings
from agent.contracts.actor import AgentActor
from agent.contracts.rag import compute_content_hash
from agent.contracts.tools import WebSearchHit, WebSearchPort
from agent.models.backoff import post_json_with_retries
from agent.observability.tracing import LangSmithTracer
from agent.tools.common import (
    check_actor_valid,
    error_tool_json,
    to_evidence_dict,
    unauthorized_tool_json,
)


class TavilySearchError(RuntimeError):
    """Raised when Tavily web search fails or returns an invalid payload."""


def _is_public_http_url(raw_url: str) -> bool:
    parsed = urlparse(raw_url.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


class HttpTavilyClient:
    """Async Tavily Search REST adapter with explicit timeouts and retries."""

    def __init__(
        self,
        *,
        settings: AgentSettings,
        http_client: httpx.AsyncClient | None = None,
        endpoint: str = "https://api.tavily.com/search",
        timeout_seconds: float = 15.0,
    ) -> None:
        self._settings = settings
        self._external_client = http_client
        self._endpoint = endpoint
        self._timeout_seconds = timeout_seconds

    @property
    def is_configured(self) -> bool:
        return self._settings.tavily_api_key is not None

    async def search(self, *, query: str, max_results: int = 5) -> list[WebSearchHit]:
        if self._settings.tavily_api_key is None:
            raise TavilySearchError("TAVILY_API_KEY is not configured.")
        cleaned = query.strip()
        if not cleaned:
            return []

        payload: dict[str, Any] = {
            "api_key": self._settings.tavily_api_key.get_secret_value(),
            "query": cleaned,
            "search_depth": "basic",
            "max_results": max(1, min(max_results, 10)),
            "include_answer": False,
        }
        raw = await post_json_with_retries(
            external_client=self._external_client,
            endpoint=self._endpoint,
            headers={"Content-Type": "application/json"},
            payload=payload,
            timeout_seconds=self._timeout_seconds,
            max_retries=1,
            error_cls=TavilySearchError,
            provider_label="Tavily",
        )
        items = raw.get("results")
        if not isinstance(items, list):
            return []

        hits: list[WebSearchHit] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            url = str(item.get("url") or "").strip()
            if not _is_public_http_url(url):
                continue
            title = str(item.get("title") or url).strip()
            content = str(item.get("content") or "").strip()
            raw_score = item.get("score")
            score = float(raw_score) if isinstance(raw_score, (int, float)) else 0.5
            pub = item.get("published_date")
            hits.append(
                WebSearchHit(
                    title=title,
                    url=url,
                    content=content[:1200],
                    score=max(0.0, min(1.0, score)),
                    published_date=str(pub) if isinstance(pub, str) else None,
                )
            )
        return hits


class TavilyWebSearchInput(BaseModel):
    """Input schema for public web search fallback."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        min_length=2,
        max_length=300,
        description="Public technical/news query (never include private Email or CV data).",
    )
    max_results: int = Field(default=4, ge=1, le=8)


def build_tavily_web_search_tool(
    *,
    web_search: WebSearchPort,
    actor: AgentActor,
    is_private: bool = False,
    tracer: LangSmithTracer | None = None,
) -> StructuredTool:
    """Build privacy-guarded `tavily_web_search` tool blocked on private corpora."""
    active_tracer = tracer or LangSmithTracer()

    async def _run_web_search(query: str, max_results: int = 4) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        if is_private:
            return json.dumps(
                {
                    "status": "blocked_private",
                    "error_message": "Tavily web search is blocked for private Email/CV queries.",
                    "hits": [],
                    "evidence": [],
                },
                ensure_ascii=False,
            )
        if not web_search.is_configured:
            return json.dumps(
                {
                    "status": "unconfigured",
                    "error_message": "TAVILY_API_KEY is not configured.",
                    "hits": [],
                    "evidence": [],
                },
                ensure_ascii=False,
            )

        async with active_tracer.trace_span(
            name="tool.tavily_web_search",
            run_type="tool",
            inputs={"tool_name": "tavily_web_search", "query": query, "max_results": max_results},
            domain_hint="news",
        ) as span:
            try:
                hits = await web_search.search(
                    query=query.strip(), max_results=max(1, min(max_results, 8))
                )
            except Exception as exc:
                span.set_error(type(exc).__name__)
                return error_tool_json("Public web search failed upstream.")

            payload = {
                "status": "ok" if hits else "empty",
                "hits": [
                    {
                        "title": hit.title,
                        "url": hit.url,
                        "content": hit.content,
                        "score": hit.score,
                        "published_date": hit.published_date,
                    }
                    for hit in hits
                ],
                "evidence": [
                    to_evidence_dict(
                        domain="news",
                        source_id=str(actor.user_id),
                        title=hit.title,
                        locator=f"web:{idx + 1}",
                        content_hash=compute_content_hash(f"{hit.url}\n{hit.content}"),
                        canonical_url=hit.url,
                        score=hit.score,
                        excerpt=hit.content[:500],
                        published_at=hit.published_date,
                    )
                    for idx, hit in enumerate(hits)
                ],
            }
            span.set_outputs({"status": payload["status"], "hit_count": len(hits)})
            return json.dumps(payload, ensure_ascii=False)

    return StructuredTool.from_function(
        coroutine=_run_web_search,
        name="tavily_web_search",
        description=(
            "Search the public web via Tavily ONLY for public AI/tech queries when "
            "internal OmniBrief knowledge is insufficient. Never call for Email or CV."
        ),
        args_schema=TavilyWebSearchInput,
        metadata={"risk_level": "read"},
    )
