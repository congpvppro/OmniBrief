"""LangGraph StructuredTool wrapping `OmniBriefQueryEngine` (`TOOL-01..03`)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from agent.contracts.actor import AgentActor
from agent.contracts.rag import CorpusDomain, EvidenceReference, RagFilters
from agent.observability.tracing import LangSmithTracer
from agent.rag.query_engine import OmniBriefQueryEngine


def _default_domains() -> list[Literal["news", "jobs", "email", "cv"]]:
    return ["news", "jobs", "email", "cv"]


class RagSearchInput(BaseModel):
    """Input schema for semantic + metadata retrieval across OmniBrief corpora."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        default="",
        max_length=500,
        description=(
            "Natural-language search query in Vietnamese or English "
            "(may be empty when filtering strictly by date/metadata)."
        ),
    )
    domains: list[Literal["news", "jobs", "email", "cv"]] = Field(
        default_factory=_default_domains,
        max_length=4,
        description="Target corpora to search (news, jobs, email, cv).",
    )
    date_from: str | None = Field(
        default=None,
        description="Optional inclusive start ISO-8601 date/datetime filter.",
    )
    date_to: str | None = Field(
        default=None,
        description="Optional inclusive end ISO-8601 date/datetime filter.",
    )
    work_mode: Literal["remote", "hybrid", "onsite", "unknown"] | None = Field(
        default=None,
        description="Optional Jobs Work Mode filter.",
    )
    job_status: Literal["new", "saved", "applied", "ignored"] | None = Field(
        default=None,
        description="Optional Jobs status filter.",
    )
    include_expired: bool = Field(
        default=False,
        description="Include expired Jobs if True; defaults to False.",
    )
    sender: str | None = Field(
        default=None,
        max_length=200,
        description="Optional Email sender substring filter (name or address).",
    )
    top_k: int = Field(
        default=5,
        ge=1,
        le=20,
        description="Maximum number of passages to return (clamped to server budget).",
    )


class EvidenceItemOutput(BaseModel):
    """Serializable Evidence Reference returned by `rag_search_knowledge`."""

    domain: CorpusDomain
    source_id: str
    title: str
    locator: str
    content_hash: str
    canonical_url: str | None = None
    score: float
    excerpt: str
    published_at: str | None = None


class RagSearchOutput(BaseModel):
    """Structured output returned by `rag_search_knowledge`."""

    query: str
    status: Literal["ok", "empty", "degraded_keyword_only", "unauthorized", "error"]
    rag_empty: bool
    retrieval_mode: Literal["hybrid", "vector", "keyword", "none"]
    evidence: list[EvidenceItemOutput] = Field(default_factory=list)
    rewritten_query: str | None = None
    error_message: str | None = None


def _parse_iso_datetime(raw: str | None, *, end_of_day: bool = False) -> datetime | None:
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip()
    is_date_only = len(cleaned) == 10 and "T" not in cleaned and " " not in cleaned
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    parsed = datetime.fromisoformat(cleaned)
    if is_date_only and end_of_day:
        parsed = parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _to_output_item(ref: EvidenceReference) -> EvidenceItemOutput:
    return EvidenceItemOutput(
        domain=ref.domain,
        source_id=str(ref.source_id),
        title=ref.title,
        locator=ref.locator,
        content_hash=ref.content_hash,
        canonical_url=ref.canonical_url,
        score=round(ref.score, 6),
        excerpt=ref.excerpt,
        published_at=ref.published_at.astimezone(UTC).isoformat() if ref.published_at else None,
    )


def _resolve_domain_hint(domains: list[Literal["news", "jobs", "email", "cv"]]) -> str | None:
    if "email" in domains:
        return "email"
    if "cv" in domains:
        return "cv"
    return None


def build_rag_search_tool(
    *,
    query_engine: OmniBriefQueryEngine,
    actor: AgentActor,
    tracer: LangSmithTracer | None = None,
    max_top_k: int = 12,
) -> StructuredTool:
    """Create the actor-bound `rag_search_knowledge` LangGraph tool."""
    active_tracer = tracer or LangSmithTracer()

    async def _run_rag_search(
        query: str = "",
        domains: list[Literal["news", "jobs", "email", "cv"]] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        work_mode: Literal["remote", "hybrid", "onsite", "unknown"] | None = None,
        job_status: Literal["new", "saved", "applied", "ignored"] | None = None,
        include_expired: bool = False,
        sender: str | None = None,
        top_k: int = 5,
    ) -> str:
        target_domains: list[Literal["news", "jobs", "email", "cv"]] = list(
            domains if domains else ["news", "jobs", "email", "cv"]
        )
        domain_hint = _resolve_domain_hint(target_domains)
        bounded_top_k = max(1, min(top_k, max_top_k))

        if not actor.is_valid():
            return RagSearchOutput(
                query=query,
                status="unauthorized",
                rag_empty=True,
                retrieval_mode="none",
                error_message="Valid authenticated ActorContext is required.",
            ).model_dump_json()

        try:
            filters = RagFilters(
                domains=tuple(target_domains),
                date_from=_parse_iso_datetime(date_from),
                date_to=_parse_iso_datetime(date_to, end_of_day=True),
                work_mode=work_mode,
                job_status=job_status,
                include_expired=include_expired,
                sender=sender,
                exclude_spam=True,
            )
        except ValueError:
            return RagSearchOutput(
                query=query,
                status="error",
                rag_empty=True,
                retrieval_mode="none",
                error_message="Invalid date filter format; expected ISO-8601 date or datetime.",
            ).model_dump_json()

        async with active_tracer.trace_span(
            name="tool.rag_search_knowledge",
            run_type="tool",
            inputs={
                "tool_name": "rag_search_knowledge",
                "query": query,
                "domains": target_domains,
                "work_mode": work_mode,
                "job_status": job_status,
                "sender": sender,
                "top_k": bounded_top_k,
            },
            domain_hint=domain_hint,
        ) as span:
            try:
                res = await query_engine.query(
                    actor=actor,
                    query=query,
                    filters=filters,
                    top_k=bounded_top_k,
                )
            except Exception as exc:
                span.set_error(type(exc).__name__)
                err_out = RagSearchOutput(
                    query=query,
                    status="error",
                    rag_empty=True,
                    retrieval_mode="none",
                    error_message="RAG knowledge lookup failed upstream.",
                )
                span.set_outputs(err_out.model_dump())
                return err_out.model_dump_json()

            out = RagSearchOutput(
                query=res.query,
                status=res.status,
                rag_empty=res.rag_empty,
                retrieval_mode=res.retrieval_mode,
                evidence=[_to_output_item(item) for item in res.evidence],
                rewritten_query=res.rewritten_query,
                error_message=res.error_message,
            )
            span.set_outputs(out.model_dump())
            return out.model_dump_json()

    return StructuredTool.from_function(
        coroutine=_run_rag_search,
        name="rag_search_knowledge",
        description=(
            "Default semantic + keyword search over indexed long-text passages across News "
            "Articles (`news`), Job Postings (`jobs`), sanitized Emails (`email`), and "
            "Master CV (`cv`). Use for deep content lookups, ALL Master CV lookups, and "
            "public AI News/Tech queries (`domains=['news']`) before web fallback. Returns "
            "EvidenceReferences and `rag_empty=true` when no passages match."
        ),
        args_schema=RagSearchInput,
        metadata={"risk_level": "read"},
    )


def to_openai_tool_schema(tool: StructuredTool) -> dict[str, Any]:
    """Convert a LangChain `StructuredTool` to OpenAI/Groq function-calling JSON schema."""
    if isinstance(tool.args_schema, type) and issubclass(tool.args_schema, BaseModel):
        parameters = tool.args_schema.model_json_schema()
    else:
        parameters = dict(tool.args_schema) if isinstance(tool.args_schema, dict) else {}
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": parameters,
        },
    }
