"""Domain-neutral RAG, model, and lifecycle Protocol contracts."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

CorpusDomain = Literal["news", "jobs", "email", "cv"]


def compute_content_hash(content: str) -> str:
    """Compute a deterministic SHA-256 digest of normalized UTF-8 source text."""
    normalized = "\n".join(line.rstrip() for line in content.strip().splitlines())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SourceDocument:
    """Normalized long-text document queued for incremental LlamaIndex chunking."""

    owner_id: UUID
    domain: CorpusDomain
    source_id: UUID
    title: str
    body: str
    content_hash: str
    canonical_url: str | None = None
    published_at: datetime | None = None
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ChunkRecord:
    """Single versioned vector chunk stored in PostgreSQL + `pgvector` or in-memory test store."""

    id: UUID
    owner_id: UUID
    domain: CorpusDomain
    source_id: UUID
    content_hash: str
    chunk_index: int
    locator: str
    chunk_text: str
    source_title: str
    canonical_url: str | None
    embedding_version: str
    embedding: tuple[float, ...] | None
    published_at: datetime | None
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class RagFilters:
    """Structured metadata filters pushed down before vector/keyword similarity ranking."""

    domains: tuple[CorpusDomain, ...] = ("news", "jobs", "email")
    date_from: datetime | None = None
    date_to: datetime | None = None
    work_mode: str | None = None
    job_status: str | None = None
    include_expired: bool = False
    sender: str | None = None
    exclude_spam: bool = True
    source_ids: tuple[UUID, ...] = ()


@dataclass(frozen=True)
class EvidenceReference:
    """Typed citation pointer mapping an Assistant claim back to a versioned source passage."""

    domain: CorpusDomain
    source_id: UUID
    title: str
    locator: str
    content_hash: str
    canonical_url: str | None
    score: float
    excerpt: str
    published_at: datetime | None = None
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class RagQueryResult:
    """Structured QueryEngine output exposing retrieved evidence plus explicit empty/error state."""

    query: str
    status: Literal["ok", "empty", "degraded_keyword_only", "error"]
    rag_empty: bool
    retrieval_mode: Literal["hybrid", "vector", "keyword", "none"]
    evidence: tuple[EvidenceReference, ...] = ()
    error_message: str | None = None


@dataclass(frozen=True)
class IndexSyncResult:
    """Outcome of indexing or deleting a SourceDocument in the RAG store."""

    source_id: UUID
    domain: CorpusDomain
    status: Literal["indexed", "skipped_unchanged", "degraded_keyword_only", "deleted"]
    chunk_count: int
    content_hash: str | None = None


@dataclass(frozen=True)
class ToolCallRequest:
    """Normalized tool invocation requested by an LLM."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ChatModelResponse:
    """Normalized chat completion result supporting optional tool calls."""

    content: str
    model: str
    tool_calls: tuple[ToolCallRequest, ...] = ()
    latency_ms: int = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


class EmbeddingPort(Protocol):
    """Port for computing dense embeddings from text."""

    @property
    def is_configured(self) -> bool: ...

    @property
    def version(self) -> str: ...

    async def embed_text(self, text: str) -> list[float] | None: ...

    async def embed_batch(self, texts: list[str]) -> list[list[float]]: ...


class ChatModelPort(Protocol):
    """Port for OpenAI-compatible chat completions with optional tool schemas."""

    @property
    def is_configured(self) -> bool: ...

    async def complete(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None = None,
        temperature: float = 0.1,
    ) -> ChatModelResponse: ...


class ChunkStorePort(Protocol):
    """Persistence port managing versioned RAG chunks scoped by `owner_id`."""

    async def get_indexed_content_hash(
        self,
        *,
        owner_id: UUID,
        domain: CorpusDomain,
        source_id: UUID,
        embedding_version: str,
    ) -> str | None: ...

    async def upsert_chunks(
        self,
        *,
        owner_id: UUID,
        domain: CorpusDomain,
        source_id: UUID,
        chunks: Sequence[ChunkRecord],
    ) -> None: ...

    async def delete_source_chunks(
        self, *, owner_id: UUID, domain: CorpusDomain, source_id: UUID
    ) -> int: ...

    async def prune_missing_sources(
        self,
        *,
        owner_id: UUID,
        domain: CorpusDomain,
        active_source_ids: set[UUID],
    ) -> int: ...

    async def search_hybrid(
        self,
        *,
        owner_id: UUID,
        query_text: str,
        query_embedding: Sequence[float],
        filters: RagFilters,
        top_k: int,
    ) -> list[tuple[ChunkRecord, float]]: ...

    async def search_keyword(
        self,
        *,
        owner_id: UUID,
        query_text: str,
        filters: RagFilters,
        top_k: int,
    ) -> list[tuple[ChunkRecord, float]]: ...

    async def list_source_chunks(
        self, *, owner_id: UUID, domain: CorpusDomain, source_id: UUID
    ) -> list[ChunkRecord]: ...


class SourceLifecyclePort(Protocol):
    """Port verifying retrieved chunks against live backend source existence and `content_hash`."""

    async def filter_valid_evidence(
        self,
        *,
        owner_id: UUID,
        candidates: Sequence[EvidenceReference],
    ) -> list[EvidenceReference]: ...
