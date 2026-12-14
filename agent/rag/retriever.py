"""Hybrid vector + keyword retriever with automatic keyword-only degradation."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from agent.contracts.rag import (
    ChunkStorePort,
    EmbeddingPort,
    EvidenceReference,
    RagFilters,
)

logger = logging.getLogger("omnibrief.agent.rag.retriever")


@dataclass(frozen=True)
class RetrievalOutcome:
    """Internal retrieval result including mode and degradation status."""

    evidence: tuple[EvidenceReference, ...]
    retrieval_mode: str
    degraded: bool


class HybridRagRetriever:
    """Retrieves top-k evidence chunks using hybrid pgvector + keyword with keyword fallback."""

    def __init__(
        self,
        *,
        chunk_store: ChunkStorePort,
        embedding_port: EmbeddingPort,
        min_score: float = 0.48,
        min_keyword_score: float = 0.05,
    ) -> None:
        self._store = chunk_store
        self._embedding_port = embedding_port
        self._min_score = min_score
        self._min_keyword_score = min_keyword_score

    async def retrieve(
        self,
        *,
        owner_id: UUID,
        query_text: str,
        filters: RagFilters,
        top_k: int = 5,
    ) -> RetrievalOutcome:
        cleaned_query = query_text.strip()
        if not cleaned_query:
            return RetrievalOutcome(evidence=(), retrieval_mode="none", degraded=False)

        degraded = False
        query_vec: list[float] | None = None
        if self._embedding_port.is_configured:
            try:
                query_vec = await self._embedding_port.embed_text(cleaned_query)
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
                query_text=cleaned_query,
                query_embedding=query_vec,
                filters=filters,
                top_k=top_k,
            )
            mode = "hybrid"
        else:
            raw_hits = await self._store.search_keyword(
                owner_id=owner_id,
                query_text=cleaned_query,
                filters=filters,
                top_k=top_k,
            )
            mode = "keyword"

        threshold = self._min_keyword_score if mode == "keyword" else self._min_score
        evidence = tuple(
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
        )
        return RetrievalOutcome(evidence=evidence, retrieval_mode=mode, degraded=degraded)
