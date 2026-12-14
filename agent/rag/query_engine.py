"""Unified QueryEngine entrypoint returning verified EvidenceReferences + LangSmith trace."""

from __future__ import annotations

from typing import Literal, cast

from agent.contracts.actor import AgentActor
from agent.contracts.rag import RagFilters, RagQueryResult, SourceLifecyclePort
from agent.observability.tracing import LangSmithTracer
from agent.rag.retriever import HybridRagRetriever


def _resolve_domain_hint(filters: RagFilters) -> str | None:
    if len(filters.domains) == 1:
        return filters.domains[0]
    if filters.domains and set(filters.domains).issubset({"email", "cv"}):
        return "email"
    return None


class OmniBriefQueryEngine:
    """Authoritative RAG QueryEngine enforcing actor scope, source version checks, and tracing."""

    def __init__(
        self,
        *,
        retriever: HybridRagRetriever,
        lifecycle_port: SourceLifecyclePort | None = None,
        tracer: LangSmithTracer | None = None,
        max_top_k: int = 12,
    ) -> None:
        self._retriever = retriever
        self._lifecycle_port = lifecycle_port
        self._tracer = tracer or LangSmithTracer()
        self._max_top_k = max_top_k

    async def query(
        self,
        *,
        actor: AgentActor,
        query: str,
        filters: RagFilters | None = None,
        top_k: int = 5,
    ) -> RagQueryResult:
        """Execute a semantic + metadata RAG query scoped to `actor.user_id`."""
        active_filters = filters or RagFilters()
        bounded_top_k = max(1, min(top_k, self._max_top_k))
        domain_hint = _resolve_domain_hint(active_filters)

        if not actor.is_valid():
            return RagQueryResult(
                query=query,
                status="error",
                rag_empty=True,
                retrieval_mode="none",
                evidence=(),
                error_message="Invalid or unverified actor context.",
            )

        trace_inputs = {
            "owner_id": str(actor.user_id),
            "query": query,
            "top_k": bounded_top_k,
            "filters": {
                "domains": list(active_filters.domains),
                "work_mode": active_filters.work_mode,
                "job_status": active_filters.job_status,
                "include_expired": active_filters.include_expired,
                "sender": active_filters.sender,
                "exclude_spam": active_filters.exclude_spam,
            },
        }

        async with self._tracer.trace_span(
            name="rag.query_engine",
            run_type="retriever",
            inputs=trace_inputs,
            domain_hint=domain_hint,
        ) as span:
            outcome = await self._retriever.retrieve(
                owner_id=actor.user_id,
                query_text=query,
                filters=active_filters,
                top_k=bounded_top_k,
            )
            evidence_list = list(outcome.evidence)
            if self._lifecycle_port is not None and evidence_list:
                evidence_list = await self._lifecycle_port.filter_valid_evidence(
                    owner_id=actor.user_id,
                    candidates=evidence_list,
                )

            rag_empty = len(evidence_list) == 0
            status: Literal["ok", "empty", "degraded_keyword_only", "error"]
            if outcome.degraded:
                status = "degraded_keyword_only"
            elif rag_empty:
                status = "empty"
            else:
                status = "ok"

            mode = cast(
                Literal["hybrid", "vector", "keyword", "none"],
                outcome.retrieval_mode if not rag_empty or outcome.degraded else "none",
            )
            result = RagQueryResult(
                query=query,
                status=status,
                rag_empty=rag_empty,
                retrieval_mode=mode,
                evidence=tuple(evidence_list),
            )
            span.set_outputs(
                {
                    "status": result.status,
                    "rag_empty": result.rag_empty,
                    "retrieval_mode": result.retrieval_mode,
                    "hit_count": len(result.evidence),
                    "evidence": [
                        {
                            "domain": item.domain,
                            "source_id": str(item.source_id),
                            "title": item.title,
                            "locator": item.locator,
                            "content_hash": item.content_hash,
                            "score": item.score,
                            "excerpt": item.excerpt,
                        }
                        for item in result.evidence
                    ],
                }
            )
            return result
