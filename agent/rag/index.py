"""Incremental RAG indexers and PostgreSQL + pgvector / in-memory chunk stores."""

from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine

from agent.contracts.rag import (
    ChunkRecord,
    ChunkStorePort,
    CorpusDomain,
    EmbeddingPort,
    IndexSyncResult,
    RagFilters,
    SourceDocument,
)
from agent.rag.ingestion import split_source_document

logger = logging.getLogger("omnibrief.agent.rag.index")

_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ_]+", re.UNICODE)


def _tokenize(text: str) -> set[str]:
    return {m.group(0).lower() for m in _TOKEN_RE.finditer(text) if len(m.group(0)) >= 2}


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _keyword_score(query_text: str, chunk: ChunkRecord) -> float:
    tokens = _tokenize(query_text)
    if not tokens:
        return 0.0
    haystack = f"{chunk.source_title}\n{chunk.chunk_text}".lower()
    matches = sum(1 for tok in tokens if tok in haystack)
    if matches == 0:
        return 0.0
    return matches / len(tokens)


def _matches_filters(chunk: ChunkRecord, filters: RagFilters) -> bool:
    if filters.domains and chunk.domain not in filters.domains:
        return False
    if filters.source_ids and chunk.source_id not in filters.source_ids:
        return False
    if filters.date_from is not None:
        if chunk.published_at is None or chunk.published_at < filters.date_from:
            return False
    if filters.date_to is not None:
        if chunk.published_at is None or chunk.published_at > filters.date_to:
            return False
    if filters.work_mode:
        if chunk.domain != "jobs":
            return False
        raw_mode = str(chunk.metadata.get("work_mode", "")).strip().lower()
        if raw_mode != filters.work_mode.strip().lower():
            return False
    if filters.job_status:
        if chunk.domain != "jobs":
            return False
        raw_status = str(chunk.metadata.get("status", "")).strip().lower()
        if raw_status != filters.job_status.strip().lower():
            return False
    if chunk.domain == "jobs" and not filters.include_expired:
        if bool(chunk.metadata.get("is_expired", False)):
            return False
    if filters.sender:
        if chunk.domain != "email":
            return False
        needle = filters.sender.strip().lower()
        from_email = str(chunk.metadata.get("from_email", "")).lower()
        from_name = str(chunk.metadata.get("from_name", "")).lower()
        if needle not in from_email and needle not in from_name:
            return False
    if chunk.domain == "email" and filters.exclude_spam:
        tray = str(chunk.metadata.get("tray", "")).strip().lower()
        if tray == "spam":
            return False
    return True


class InMemoryChunkStore:
    """Deterministic `ChunkStorePort` implementation for unit & seam verification."""

    def __init__(self) -> None:
        self._chunks: dict[tuple[UUID, CorpusDomain, UUID], list[ChunkRecord]] = {}

    async def get_indexed_content_hash(
        self,
        *,
        owner_id: UUID,
        domain: CorpusDomain,
        source_id: UUID,
        embedding_version: str,
    ) -> str | None:
        rows = self._chunks.get((owner_id, domain, source_id), [])
        if not rows:
            return None
        first = rows[0]
        if first.embedding_version != embedding_version or first.embedding is None:
            return None
        return first.content_hash

    async def upsert_chunks(
        self,
        *,
        owner_id: UUID,
        domain: CorpusDomain,
        source_id: UUID,
        chunks: Sequence[ChunkRecord],
    ) -> None:
        self._chunks[(owner_id, domain, source_id)] = list(chunks)

    async def delete_source_chunks(
        self, *, owner_id: UUID, domain: CorpusDomain, source_id: UUID
    ) -> int:
        existing = self._chunks.pop((owner_id, domain, source_id), [])
        return len(existing)

    async def prune_missing_sources(
        self,
        *,
        owner_id: UUID,
        domain: CorpusDomain,
        active_source_ids: set[UUID],
    ) -> int:
        to_delete = [
            key
            for key in self._chunks
            if key[0] == owner_id and key[1] == domain and key[2] not in active_source_ids
        ]
        removed = 0
        for key in to_delete:
            removed += len(self._chunks.pop(key, []))
        return removed

    async def list_source_chunks(
        self, *, owner_id: UUID, domain: CorpusDomain, source_id: UUID
    ) -> list[ChunkRecord]:
        return list(self._chunks.get((owner_id, domain, source_id), []))

    async def search_hybrid(
        self,
        *,
        owner_id: UUID,
        query_text: str,
        query_embedding: Sequence[float],
        filters: RagFilters,
        top_k: int,
    ) -> list[tuple[ChunkRecord, float]]:
        scored: list[tuple[ChunkRecord, float]] = []
        for (row_owner, _, _), chunks in self._chunks.items():
            if row_owner != owner_id:
                continue
            for chunk in chunks:
                if not _matches_filters(chunk, filters):
                    continue
                kw = _keyword_score(query_text, chunk)
                vec = (
                    _cosine_similarity(query_embedding, chunk.embedding)
                    if chunk.embedding is not None
                    else 0.0
                )
                if chunk.embedding is not None:
                    score = max(0.78 * vec + 0.22 * kw, 0.75 * kw)
                else:
                    score = kw
                if score > 0.05:
                    scored.append((chunk, round(score, 6)))
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_k]

    async def search_keyword(
        self,
        *,
        owner_id: UUID,
        query_text: str,
        filters: RagFilters,
        top_k: int,
    ) -> list[tuple[ChunkRecord, float]]:
        cleaned = query_text.strip()
        if not cleaned:
            matched = [
                chunk
                for (row_owner, _, _), chunks in self._chunks.items()
                if row_owner == owner_id
                for chunk in chunks
                if _matches_filters(chunk, filters)
            ]
            matched.sort(
                key=lambda c: (
                    c.published_at.timestamp() if c.published_at is not None else float("-inf"),
                    -c.chunk_index,
                ),
                reverse=True,
            )
            return [(chunk, 0.75) for chunk in matched[:top_k]]

        scored: list[tuple[ChunkRecord, float]] = []
        for (row_owner, _, _), chunks in self._chunks.items():
            if row_owner != owner_id:
                continue
            for chunk in chunks:
                if not _matches_filters(chunk, filters):
                    continue
                kw = _keyword_score(query_text, chunk)
                if kw > 0.0:
                    scored.append((chunk, round(kw, 6)))
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_k]


_SELECT_INDEXED_HASH_SQL = sa.text(
    """
    SELECT content_hash
    FROM rag_chunks
    WHERE owner_id = :owner_id
      AND domain = :domain
      AND source_id = :source_id
      AND embedding_version = :embedding_version
      AND embedding IS NOT NULL
    ORDER BY chunk_index ASC
    LIMIT 1
    """
)

_DELETE_SOURCE_CHUNKS_SQL = sa.text(
    """
    DELETE FROM rag_chunks
    WHERE owner_id = :owner_id
      AND domain = :domain
      AND source_id = :source_id
    """
)

_INSERT_CHUNK_SQL = sa.text(
    """
    INSERT INTO rag_chunks (
        id,
        owner_id,
        domain,
        source_id,
        content_hash,
        chunk_index,
        locator,
        chunk_text,
        source_title,
        canonical_url,
        embedding_version,
        embedding,
        published_at,
        metadata_json,
        indexed_at,
        updated_at
    ) VALUES (
        :id,
        :owner_id,
        :domain,
        :source_id,
        :content_hash,
        :chunk_index,
        :locator,
        :chunk_text,
        :source_title,
        :canonical_url,
        :embedding_version,
        CAST(:embedding_literal AS vector),
        :published_at,
        CAST(:metadata_json AS jsonb),
        :now_utc,
        :now_utc
    )
    """
)

_SELECT_SOURCE_CHUNKS_SQL = sa.text(
    """
    SELECT
        id,
        owner_id,
        domain,
        source_id,
        content_hash,
        chunk_index,
        locator,
        chunk_text,
        source_title,
        canonical_url,
        embedding_version,
        published_at,
        metadata_json,
        (embedding IS NOT NULL) AS has_embedding
    FROM rag_chunks
    WHERE owner_id = :owner_id
      AND domain = :domain
      AND source_id = :source_id
    ORDER BY chunk_index ASC
    """
)

_PRUNE_ALL_DOMAIN_SQL = sa.text(
    """
    DELETE FROM rag_chunks
    WHERE owner_id = :owner_id
      AND domain = :domain
    """
)

_PRUNE_MISSING_DOMAIN_SQL = sa.text(
    """
    DELETE FROM rag_chunks
    WHERE owner_id = :owner_id
      AND domain = :domain
      AND NOT (source_id = ANY(CAST(:active_ids AS uuid[])))
    """
)

_SEARCH_HYBRID_SQL = sa.text(
    """
    SELECT
        id,
        owner_id,
        domain,
        source_id,
        content_hash,
        chunk_index,
        locator,
        chunk_text,
        source_title,
        canonical_url,
        embedding_version,
        published_at,
        metadata_json,
        CASE
            WHEN embedding IS NOT NULL THEN
                0.78 * GREATEST(0.0, 1.0 - (embedding <=> CAST(:query_vec AS vector)))
                + 0.22 * CASE
                    WHEN :has_keywords AND EXISTS (
                        SELECT 1
                        FROM unnest(CAST(:keyword_patterns AS text[])) AS pat
                        WHERE chunk_text ILIKE pat OR source_title ILIKE pat
                    )
                    THEN 1.0 ELSE 0.0
                END
            ELSE
                CASE
                    WHEN :has_keywords AND EXISTS (
                        SELECT 1
                        FROM unnest(CAST(:keyword_patterns AS text[])) AS pat
                        WHERE chunk_text ILIKE pat OR source_title ILIKE pat
                    )
                    THEN 0.5 ELSE 0.0
                END
        END AS score
    FROM rag_chunks
    WHERE owner_id = :owner_id
      AND domain = ANY(CAST(:domains AS text[]))
      AND (
          NOT :filter_by_source_ids
          OR source_id = ANY(CAST(:source_ids AS uuid[]))
      )
      AND (
          CAST(:date_from AS timestamptz) IS NULL
          OR published_at >= CAST(:date_from AS timestamptz)
      )
      AND (
          CAST(:date_to AS timestamptz) IS NULL
          OR published_at <= CAST(:date_to AS timestamptz)
      )
      AND (
          CAST(:work_mode AS text) IS NULL
          OR (
              domain = 'jobs'
              AND LOWER(COALESCE(metadata_json->>'work_mode', ''))
              = LOWER(CAST(:work_mode AS text))
          )
      )
      AND (
          CAST(:job_status AS text) IS NULL
          OR (
              domain = 'jobs'
              AND LOWER(COALESCE(metadata_json->>'status', ''))
              = LOWER(CAST(:job_status AS text))
          )
      )
      AND (
          domain <> 'jobs'
          OR :include_expired
          OR LOWER(COALESCE(metadata_json->>'is_expired', 'false')) <> 'true'
      )
      AND (
          CAST(:sender_pattern AS text) IS NULL
          OR (
              domain = 'email'
              AND (
                  COALESCE(metadata_json->>'from_email', '') ILIKE CAST(:sender_pattern AS text)
                  OR COALESCE(metadata_json->>'from_name', '') ILIKE CAST(:sender_pattern AS text)
              )
          )
      )
      AND (
          domain <> 'email'
          OR NOT :exclude_spam
          OR LOWER(COALESCE(metadata_json->>'tray', '')) <> 'spam'
      )
    ORDER BY score DESC, published_at DESC NULLS LAST, chunk_index ASC
    LIMIT :candidate_limit
    """
)

_SEARCH_KEYWORD_SQL = sa.text(
    """
    SELECT
        id,
        owner_id,
        domain,
        source_id,
        content_hash,
        chunk_index,
        locator,
        chunk_text,
        source_title,
        canonical_url,
        embedding_version,
        published_at,
        metadata_json
    FROM rag_chunks
    WHERE owner_id = :owner_id
      AND domain = ANY(CAST(:domains AS text[]))
      AND (
          NOT :filter_by_source_ids
          OR source_id = ANY(CAST(:source_ids AS uuid[]))
      )
      AND (
          CAST(:date_from AS timestamptz) IS NULL
          OR published_at >= CAST(:date_from AS timestamptz)
      )
      AND (
          CAST(:date_to AS timestamptz) IS NULL
          OR published_at <= CAST(:date_to AS timestamptz)
      )
      AND (
          CAST(:work_mode AS text) IS NULL
          OR (
              domain = 'jobs'
              AND LOWER(COALESCE(metadata_json->>'work_mode', ''))
              = LOWER(CAST(:work_mode AS text))
          )
      )
      AND (
          CAST(:job_status AS text) IS NULL
          OR (
              domain = 'jobs'
              AND LOWER(COALESCE(metadata_json->>'status', ''))
              = LOWER(CAST(:job_status AS text))
          )
      )
      AND (
          domain <> 'jobs'
          OR :include_expired
          OR LOWER(COALESCE(metadata_json->>'is_expired', 'false')) <> 'true'
      )
      AND (
          CAST(:sender_pattern AS text) IS NULL
          OR (
              domain = 'email'
              AND (
                  COALESCE(metadata_json->>'from_email', '') ILIKE CAST(:sender_pattern AS text)
                  OR COALESCE(metadata_json->>'from_name', '') ILIKE CAST(:sender_pattern AS text)
              )
          )
      )
      AND (
          domain <> 'email'
          OR NOT :exclude_spam
          OR LOWER(COALESCE(metadata_json->>'tray', '')) <> 'spam'
      )
      AND (
          NOT :has_keywords
          OR EXISTS (
              SELECT 1
              FROM unnest(CAST(:keyword_patterns AS text[])) AS pat
              WHERE chunk_text ILIKE pat OR source_title ILIKE pat
          )
      )
    ORDER BY published_at DESC NULLS LAST, chunk_index ASC
    LIMIT :candidate_limit
    """
)


def _format_vector_literal(vec: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(v):.8f}" for v in vec) + "]"


def _row_to_chunk_record(row: Any, *, dummy_vec: bool = False) -> ChunkRecord:
    raw_meta = row["metadata_json"]
    metadata = dict(raw_meta) if isinstance(raw_meta, dict) else {}
    return ChunkRecord(
        id=row["id"],
        owner_id=row["owner_id"],
        domain=row["domain"],
        source_id=row["source_id"],
        content_hash=row["content_hash"],
        chunk_index=int(row["chunk_index"]),
        locator=row["locator"],
        chunk_text=row["chunk_text"],
        source_title=row["source_title"],
        canonical_url=row["canonical_url"],
        embedding_version=row["embedding_version"],
        embedding=(0.0,) if dummy_vec else None,
        published_at=row["published_at"],
        metadata=metadata,
    )


def _build_filter_params(owner_id: UUID, filters: RagFilters) -> dict[str, Any]:
    domains = list(filters.domains) if filters.domains else ["news", "jobs", "email"]
    return {
        "owner_id": owner_id,
        "domains": domains,
        "filter_by_source_ids": len(filters.source_ids) > 0,
        "source_ids": list(filters.source_ids),
        "date_from": filters.date_from,
        "date_to": filters.date_to,
        "work_mode": filters.work_mode.strip() if filters.work_mode else None,
        "job_status": filters.job_status.strip() if filters.job_status else None,
        "include_expired": filters.include_expired,
        "sender_pattern": f"%{filters.sender.strip()}%" if filters.sender else None,
        "exclude_spam": filters.exclude_spam,
    }


class PostgresPgVectorChunkStore:
    """PostgreSQL + `pgvector` implementation of `ChunkStorePort`."""

    def __init__(self, *, engine: AsyncEngine) -> None:
        self._engine = engine

    async def get_indexed_content_hash(
        self,
        *,
        owner_id: UUID,
        domain: CorpusDomain,
        source_id: UUID,
        embedding_version: str,
    ) -> str | None:
        async with self._engine.connect() as conn:
            result = await conn.execute(
                _SELECT_INDEXED_HASH_SQL,
                {
                    "owner_id": owner_id,
                    "domain": domain,
                    "source_id": source_id,
                    "embedding_version": embedding_version,
                },
            )
            row = result.first()
            return str(row[0]) if row is not None else None

    async def upsert_chunks(
        self,
        *,
        owner_id: UUID,
        domain: CorpusDomain,
        source_id: UUID,
        chunks: Sequence[ChunkRecord],
    ) -> None:
        now_utc = datetime.now(UTC)
        async with self._engine.begin() as conn:
            await conn.execute(
                _DELETE_SOURCE_CHUNKS_SQL,
                {"owner_id": owner_id, "domain": domain, "source_id": source_id},
            )
            if chunks:
                rows_payload = [
                    {
                        "id": chunk.id,
                        "owner_id": chunk.owner_id,
                        "domain": chunk.domain,
                        "source_id": chunk.source_id,
                        "content_hash": chunk.content_hash,
                        "chunk_index": chunk.chunk_index,
                        "locator": chunk.locator,
                        "chunk_text": chunk.chunk_text,
                        "source_title": chunk.source_title,
                        "canonical_url": chunk.canonical_url,
                        "embedding_version": chunk.embedding_version,
                        "embedding_literal": (
                            _format_vector_literal(chunk.embedding)
                            if chunk.embedding is not None
                            else None
                        ),
                        "published_at": chunk.published_at,
                        "metadata_json": json.dumps(chunk.metadata, ensure_ascii=False),
                        "now_utc": now_utc,
                    }
                    for chunk in chunks
                ]
                await conn.execute(_INSERT_CHUNK_SQL, rows_payload)

    async def delete_source_chunks(
        self, *, owner_id: UUID, domain: CorpusDomain, source_id: UUID
    ) -> int:
        async with self._engine.begin() as conn:
            res = await conn.execute(
                _DELETE_SOURCE_CHUNKS_SQL,
                {"owner_id": owner_id, "domain": domain, "source_id": source_id},
            )
            return int(res.rowcount or 0)

    async def prune_missing_sources(
        self,
        *,
        owner_id: UUID,
        domain: CorpusDomain,
        active_source_ids: set[UUID],
    ) -> int:
        async with self._engine.begin() as conn:
            if not active_source_ids:
                res = await conn.execute(
                    _PRUNE_ALL_DOMAIN_SQL,
                    {"owner_id": owner_id, "domain": domain},
                )
            else:
                res = await conn.execute(
                    _PRUNE_MISSING_DOMAIN_SQL,
                    {
                        "owner_id": owner_id,
                        "domain": domain,
                        "active_ids": list(active_source_ids),
                    },
                )
            return int(res.rowcount or 0)

    async def list_source_chunks(
        self, *, owner_id: UUID, domain: CorpusDomain, source_id: UUID
    ) -> list[ChunkRecord]:
        async with self._engine.connect() as conn:
            res = await conn.execute(
                _SELECT_SOURCE_CHUNKS_SQL,
                {"owner_id": owner_id, "domain": domain, "source_id": source_id},
            )
            rows = res.mappings().all()
            return [_row_to_chunk_record(row, dummy_vec=bool(row["has_embedding"])) for row in rows]

    async def search_hybrid(
        self,
        *,
        owner_id: UUID,
        query_text: str,
        query_embedding: Sequence[float],
        filters: RagFilters,
        top_k: int,
    ) -> list[tuple[ChunkRecord, float]]:
        tokens = sorted(_tokenize(query_text))
        keyword_patterns = [f"%{tok}%" for tok in tokens[:8]]
        params = {
            **_build_filter_params(owner_id, filters),
            "query_vec": _format_vector_literal(query_embedding),
            "has_keywords": bool(keyword_patterns),
            "keyword_patterns": keyword_patterns,
            "candidate_limit": max(top_k * 4, 20),
        }
        async with self._engine.connect() as conn:
            res = await conn.execute(_SEARCH_HYBRID_SQL, params)
            rows = res.mappings().all()

        results: list[tuple[ChunkRecord, float]] = []
        for row in rows:
            chunk = _row_to_chunk_record(row)
            kw = _keyword_score(query_text, chunk)
            raw_score = float(row["score"])
            combined = max(raw_score, 0.75 * kw)
            if combined > 0.05:
                results.append((chunk, round(combined, 6)))
        results.sort(key=lambda item: item[1], reverse=True)
        return results[:top_k]

    async def search_keyword(
        self,
        *,
        owner_id: UUID,
        query_text: str,
        filters: RagFilters,
        top_k: int,
    ) -> list[tuple[ChunkRecord, float]]:
        cleaned = query_text.strip()
        tokens = sorted(_tokenize(cleaned)) if cleaned else []
        keyword_patterns = [f"%{tok}%" for tok in tokens[:8]]
        has_keywords = bool(keyword_patterns)
        if cleaned and not has_keywords:
            return []
        params = {
            **_build_filter_params(owner_id, filters),
            "has_keywords": has_keywords,
            "keyword_patterns": keyword_patterns,
            "candidate_limit": max(top_k * 20, 100) if has_keywords else max(top_k, 1),
        }
        async with self._engine.connect() as conn:
            res = await conn.execute(_SEARCH_KEYWORD_SQL, params)
            rows = res.mappings().all()

        if not has_keywords:
            return [(_row_to_chunk_record(row), 0.75) for row in rows[:top_k]]

        scored: list[tuple[ChunkRecord, float]] = []
        for row in rows:
            chunk = _row_to_chunk_record(row)
            kw = _keyword_score(query_text, chunk)
            if kw > 0.0:
                scored.append((chunk, round(kw, 6)))
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:top_k]


class RagIndexer:
    """Incremental chunker and embedder orchestrating `content_hash` deduplication."""

    def __init__(
        self,
        *,
        chunk_store: ChunkStorePort,
        embedding_port: EmbeddingPort,
        chunk_size: int = 512,
        chunk_overlap: int = 64,
    ) -> None:
        self._store = chunk_store
        self._embedding_port = embedding_port
        self._chunk_size = chunk_size
        self._chunk_overlap = chunk_overlap

    async def upsert_document(self, doc: SourceDocument) -> IndexSyncResult:
        """Index a document only if its `content_hash` or embedding version changed."""
        version = self._embedding_port.version
        existing_hash = await self._store.get_indexed_content_hash(
            owner_id=doc.owner_id,
            domain=doc.domain,
            source_id=doc.source_id,
            embedding_version=version,
        )
        if existing_hash == doc.content_hash:
            existing_chunks = await self._store.list_source_chunks(
                owner_id=doc.owner_id,
                domain=doc.domain,
                source_id=doc.source_id,
            )
            return IndexSyncResult(
                source_id=doc.source_id,
                domain=doc.domain,
                status="skipped_unchanged",
                chunk_count=len(existing_chunks),
                content_hash=doc.content_hash,
            )

        raw_chunks = split_source_document(
            doc,
            chunk_size=self._chunk_size,
            chunk_overlap=self._chunk_overlap,
            embedding_version=version,
        )
        if not raw_chunks:
            deleted = await self._store.delete_source_chunks(
                owner_id=doc.owner_id, domain=doc.domain, source_id=doc.source_id
            )
            return IndexSyncResult(
                source_id=doc.source_id,
                domain=doc.domain,
                status="deleted" if deleted > 0 else "skipped_unchanged",
                chunk_count=0,
                content_hash=doc.content_hash,
            )

        degraded = False
        final_chunks = list(raw_chunks)
        if self._embedding_port.is_configured:
            try:
                vectors = await self._embedding_port.embed_batch(
                    [chunk.chunk_text for chunk in raw_chunks]
                )
                if len(vectors) != len(raw_chunks):
                    degraded = True
                else:
                    final_chunks = [
                        replace(chunk, embedding=tuple(vec))
                        for chunk, vec in zip(raw_chunks, vectors, strict=True)
                    ]
            except Exception as exc:
                degraded = True
                logger.warning(
                    "rag_embedding_degraded_to_keyword_only",
                    extra={
                        "domain": doc.domain,
                        "source_id": str(doc.source_id),
                        "error_type": type(exc).__name__,
                    },
                )
        else:
            degraded = True

        await self._store.upsert_chunks(
            owner_id=doc.owner_id,
            domain=doc.domain,
            source_id=doc.source_id,
            chunks=final_chunks,
        )
        return IndexSyncResult(
            source_id=doc.source_id,
            domain=doc.domain,
            status="degraded_keyword_only" if degraded else "indexed",
            chunk_count=len(final_chunks),
            content_hash=doc.content_hash,
        )

    async def delete_source(self, *, owner_id: UUID, domain: CorpusDomain, source_id: UUID) -> int:
        """Delete all indexed chunks belonging to a deleted or expired source."""
        return await self._store.delete_source_chunks(
            owner_id=owner_id, domain=domain, source_id=source_id
        )

    async def prune_missing_sources(
        self,
        *,
        owner_id: UUID,
        domain: CorpusDomain,
        active_source_ids: set[UUID],
    ) -> int:
        """Remove chunks for any source no longer active or eligible in PostgreSQL."""
        return await self._store.prune_missing_sources(
            owner_id=owner_id, domain=domain, active_source_ids=active_source_ids
        )
