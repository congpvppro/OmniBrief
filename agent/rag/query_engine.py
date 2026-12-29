"""Deep unified QueryEngine owning retrieval, grading, reranking, and single-retry rewrite."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import Literal, cast
from uuid import UUID

from agent.contracts.actor import AgentActor
from agent.contracts.rag import (
    ChatModelPort,
    ChunkStorePort,
    EmbeddingPort,
    EvidenceReference,
    RagFilters,
    RagQueryResult,
)
from agent.observability.tracing import LangSmithTracer
from agent.prompts.rag import QUERY_REWRITE_SYSTEM_PROMPT

logger = logging.getLogger("omnibrief.agent.rag.query_engine")

_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ_]+", re.UNICODE)
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "what",
        "which",
        "are",
        "của",
        "và",
        "là",
        "có",
        "cho",
        "nào",
        "gì",
        "về",
        "trong",
        "tôi",
    }
)
_SYNONYMS: dict[str, str] = {
    "moe": "Mixture of Experts sparse routing",
    "jd": "job description requirements",
    "cv": "resume experience skills",
    "hạn": "deadline due date before",
    "deadline": "due date confirm before",
    "lương": "salary compensation VND USD",
    "remote": "work from home APAC remote",
}
_FILLER_RE = re.compile(r"\b(cho tôi|giúp tôi|please|find|search|about|về|là gì)\b", re.IGNORECASE)


def _all_tokens(text: str) -> set[str]:
    return {m.group(0).lower() for m in _TOKEN_RE.finditer(text) if len(m.group(0)) >= 2}


def _content_tokens(text: str) -> set[str]:
    return {tok for tok in _all_tokens(text) if tok not in _STOPWORDS}


def _lexical_overlap_ratio(query_tokens: set[str], ref: EvidenceReference) -> float:
    if not query_tokens:
        return 0.0
    haystack = f"{ref.title}\n{ref.excerpt}".lower()
    hits = sum(1 for tok in query_tokens if tok in haystack)
    return hits / len(query_tokens)


def _has_explicit_metadata_filter(filters: RagFilters) -> bool:
    return any(
        (
            filters.date_from is not None,
            filters.date_to is not None,
            filters.work_mode is not None,
            filters.job_status is not None,
            filters.sender is not None,
            bool(filters.source_ids),
        )
    )


def _resolve_domain_hint(filters: RagFilters) -> str | None:
    if len(filters.domains) == 1:
        return filters.domains[0]
    if filters.domains and set(filters.domains).issubset({"email", "cv"}):
        return "email"
    return None


def _deterministic_rewrite(original_query: str) -> str:
    attempted_lower = original_query.strip().lower()
    stripped = _FILLER_RE.sub(" ", original_query)
    cleaned = " ".join(stripped.split()).strip() or original_query.strip()
    expansions = [extra for key, extra in _SYNONYMS.items() if key in cleaned.lower()]
    if expansions:
        rewritten = f"{cleaned} {' '.join(expansions[:2])}".strip()
    elif cleaned.lower() != attempted_lower:
        rewritten = cleaned
    else:
        rewritten = f"{cleaned} details requirements summary"
    return rewritten[:300]


def _serialize_evidence(evidence: Sequence[EvidenceReference]) -> list[dict[str, object]]:
    return [
        {
            "domain": item.domain,
            "source_id": str(item.source_id),
            "title": item.title,
            "locator": item.locator,
            "content_hash": item.content_hash,
            "score": item.score,
            "excerpt": item.excerpt,
        }
        for item in evidence
    ]


class OmniBriefQueryEngine:
    """Authoritative RAG QueryEngine: retrieve -> grade -> rerank -> optional single rewrite."""

    def __init__(
        self,
        *,
        chunk_store: ChunkStorePort,
        embedding_port: EmbeddingPort,
        chat_model: ChatModelPort | None = None,
        tracer: LangSmithTracer | None = None,
        max_top_k: int = 12,
        min_score: float = 0.48,
        min_keyword_score: float = 0.05,
        min_grade_semantic_score: float = 0.68,
        min_grade_overlap_ratio: float = 0.2,
        is_cloud_llm: bool = True,
        allow_cloud_for_email: bool = False,
        allow_cloud_for_cv: bool = False,
    ) -> None:
        self._store = chunk_store
        self._embedding_port = embedding_port
        self._chat_model = chat_model
        self._tracer = tracer or LangSmithTracer()
        self._max_top_k = max_top_k
        self._min_score = min_score
        self._min_keyword_score = min_keyword_score
        self._min_grade_semantic_score = min_grade_semantic_score
        self._min_grade_overlap_ratio = min_grade_overlap_ratio
        self._is_cloud_llm = is_cloud_llm
        self._allow_cloud_for_email = allow_cloud_for_email
        self._allow_cloud_for_cv = allow_cloud_for_cv

    def _can_use_llm_rewrite(self, filters: RagFilters) -> bool:
        if self._chat_model is None or not self._chat_model.is_configured:
            return False
        if self._is_cloud_llm:
            domains = {d.lower() for d in filters.domains}
            if "email" in domains and not self._allow_cloud_for_email:
                return False
            if "cv" in domains and not self._allow_cloud_for_cv:
                return False
        return True

    async def _rewrite_once(
        self,
        *,
        query_text: str,
        filters: RagFilters,
        domain_hint: str | None,
    ) -> str | None:
        original_lower = query_text.strip().lower()
        candidate: str | None = None

        if self._can_use_llm_rewrite(filters) and self._chat_model is not None:
            try:
                async with self._tracer.trace_span(
                    name="rag.query_rewrite",
                    run_type="llm",
                    inputs={"original_query": query_text},
                    domain_hint=domain_hint,
                ) as rewrite_span:
                    resp = await self._chat_model.complete(
                        messages=[
                            {"role": "system", "content": QUERY_REWRITE_SYSTEM_PROMPT},
                            {"role": "user", "content": f"Original query: {query_text}"},
                        ],
                        temperature=0.1,
                    )
                    llm_candidate = resp.content.strip().strip('"').strip("'")[:300]
                    rewrite_span.set_outputs(
                        {
                            "model": resp.model,
                            "latency_ms": resp.latency_ms,
                            "prompt_tokens": resp.prompt_tokens,
                            "completion_tokens": resp.completion_tokens,
                            "rewritten_query": llm_candidate,
                        }
                    )
                    if llm_candidate and llm_candidate.lower() != original_lower:
                        candidate = llm_candidate
            except Exception as exc:
                logger.warning(
                    "query_rewrite_llm_fallback",
                    extra={"error_type": type(exc).__name__},
                )

        if candidate is None:
            det_candidate = _deterministic_rewrite(query_text)
            if det_candidate and det_candidate.lower() != original_lower:
                candidate = det_candidate

        return candidate

    def _grade_and_rerank(
        self,
        *,
        query_text: str,
        candidates: Sequence[EvidenceReference],
        mode: str,
        top_k: int,
    ) -> list[EvidenceReference]:
        if not candidates:
            return []

        grade_tokens = _content_tokens(query_text)
        survivors: list[EvidenceReference] = []
        for ref in candidates:
            overlap = _lexical_overlap_ratio(grade_tokens, ref)
            if mode == "keyword":
                keep = (
                    overlap >= self._min_grade_overlap_ratio
                    and ref.score >= self._min_keyword_score
                ) or ref.score >= 0.25
            else:
                keep = ref.score >= self._min_grade_semantic_score or (
                    overlap >= self._min_grade_overlap_ratio and ref.score >= 0.25
                )
            if keep:
                survivors.append(ref)

        if not survivors:
            return []

        q_tokens = _all_tokens(query_text)
        seen: set[tuple[str, str, str]] = set()
        scored: list[tuple[float, EvidenceReference]] = []
        for ref in survivors:
            key = (ref.domain, str(ref.source_id), ref.locator)
            if key in seen:
                continue
            seen.add(key)
            excerpt_tokens = _all_tokens(ref.excerpt)
            title_tokens = _all_tokens(ref.title)
            overlap_excerpt = len(q_tokens & excerpt_tokens) / max(1, len(q_tokens))
            overlap_title = len(q_tokens & title_tokens) / max(1, len(q_tokens))
            rank_score = 0.65 * ref.score + 0.25 * overlap_excerpt + 0.10 * overlap_title
            scored.append((rank_score, ref))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [ref for _, ref in scored[: max(1, top_k)]]

    async def _retrieve_and_rank(
        self,
        *,
        owner_id: UUID,
        query_text: str,
        filters: RagFilters,
        top_k: int,
    ) -> tuple[list[EvidenceReference], str, bool]:
        degraded = False
        query_vec: list[float] | None = None
        if self._embedding_port.is_configured:
            try:
                query_vec = await self._embedding_port.embed_text(query_text)
                if query_vec is None:
                    degraded = True
            except Exception as exc:
                degraded = True
                logger.warning(
                    "rag_query_embedding_fallback",
                    extra={"error_type": type(exc).__name__},
                )
        else:
            degraded = True

        if query_vec is not None and not degraded:
            raw_hits = await self._store.search_hybrid(
                owner_id=owner_id,
                query_text=query_text,
                query_embedding=query_vec,
                filters=filters,
                top_k=top_k,
            )
            mode = "hybrid"
        else:
            raw_hits = await self._store.search_keyword(
                owner_id=owner_id,
                query_text=query_text,
                filters=filters,
                top_k=top_k,
            )
            mode = "keyword"

        threshold = self._min_keyword_score if mode == "keyword" else self._min_score
        raw_refs = [
            EvidenceReference(
                domain=chunk.domain,
                source_id=chunk.source_id,
                title=chunk.source_title,
                locator=chunk.locator,
                content_hash=chunk.content_hash,
                canonical_url=chunk.canonical_url,
                score=float(score),
                excerpt=chunk.chunk_text,
                published_at=chunk.published_at,
                metadata=dict(chunk.metadata),
            )
            for chunk, score in raw_hits
            if score >= threshold
        ]
        ranked = self._grade_and_rerank(
            query_text=query_text,
            candidates=raw_refs,
            mode=mode,
            top_k=top_k,
        )
        return ranked, mode, degraded

    async def query(
        self,
        *,
        actor: AgentActor,
        query: str,
        filters: RagFilters | None = None,
        top_k: int = 5,
    ) -> RagQueryResult:
        """Execute hybrid/keyword retrieval, deterministic grading/reranking, and 1× rewrite."""
        active_filters = filters or RagFilters()
        bounded_top_k = max(1, min(top_k, self._max_top_k))
        domain_hint = _resolve_domain_hint(active_filters)
        cleaned_query = query.strip()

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
            rewritten_query: str | None = None

            # Metadata-only lookup: bypass lexical grading and query rewriting
            if not cleaned_query:
                if not _has_explicit_metadata_filter(active_filters):
                    empty_res = RagQueryResult(
                        query=query,
                        status="empty",
                        rag_empty=True,
                        retrieval_mode="none",
                        evidence=(),
                    )
                    span.set_outputs(
                        {
                            "status": empty_res.status,
                            "rag_empty": True,
                            "retrieval_mode": "none",
                            "hit_count": 0,
                            "rewritten_query": None,
                            "evidence": [],
                        }
                    )
                    return empty_res

                raw_hits = await self._store.search_keyword(
                    owner_id=actor.user_id,
                    query_text="",
                    filters=active_filters,
                    top_k=bounded_top_k,
                )
                evidence_list = [
                    EvidenceReference(
                        domain=chunk.domain,
                        source_id=chunk.source_id,
                        title=chunk.source_title,
                        locator=chunk.locator,
                        content_hash=chunk.content_hash,
                        canonical_url=chunk.canonical_url,
                        score=float(score),
                        excerpt=chunk.chunk_text,
                        published_at=chunk.published_at,
                        metadata=dict(chunk.metadata),
                    )
                    for chunk, score in raw_hits
                    if score >= self._min_keyword_score
                ]
                mode_raw = "keyword"
                degraded = False
            else:
                evidence_list, mode_raw, degraded = await self._retrieve_and_rank(
                    owner_id=actor.user_id,
                    query_text=cleaned_query,
                    filters=active_filters,
                    top_k=bounded_top_k,
                )
                if not evidence_list:
                    candidate = await self._rewrite_once(
                        query_text=cleaned_query,
                        filters=active_filters,
                        domain_hint=domain_hint,
                    )
                    if candidate is not None:
                        rewritten_query = candidate
                        retry_evidence, retry_mode, retry_degraded = await self._retrieve_and_rank(
                            owner_id=actor.user_id,
                            query_text=candidate,
                            filters=active_filters,
                            top_k=bounded_top_k,
                        )
                        degraded = degraded or retry_degraded
                        if retry_evidence:
                            evidence_list = retry_evidence
                            mode_raw = retry_mode

            rag_empty = len(evidence_list) == 0
            status: Literal["ok", "empty", "degraded_keyword_only", "error"]
            if degraded:
                status = "degraded_keyword_only"
            elif rag_empty:
                status = "empty"
            else:
                status = "ok"

            mode = cast(
                Literal["hybrid", "vector", "keyword", "none"],
                mode_raw if not rag_empty or degraded else "none",
            )
            result = RagQueryResult(
                query=query,
                status=status,
                rag_empty=rag_empty,
                retrieval_mode=mode,
                evidence=tuple(evidence_list),
                rewritten_query=rewritten_query,
            )
            span.set_outputs(
                {
                    "status": result.status,
                    "rag_empty": result.rag_empty,
                    "retrieval_mode": result.retrieval_mode,
                    "hit_count": len(result.evidence),
                    "rewritten_query": result.rewritten_query,
                    "evidence": _serialize_evidence(result.evidence),
                }
            )
            return result
