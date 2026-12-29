"""Incremental LlamaIndex RAG indexer hook for Master CV (`domain='cv'`)."""

from __future__ import annotations

from urllib.parse import urlparse
from uuid import UUID

from agent.config import AgentSettings
from agent.contracts.rag import ChunkStorePort, EmbeddingPort
from agent.models.embedding import OpenAICompatibleEmbeddingAdapter
from agent.rag.index import InMemoryChunkStore, PostgresPgVectorChunkStore, RagIndexer
from agent.rag.ingestion import build_master_cv_document
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.cv.domain import MasterCvRecord


def _is_cloud_url(base_url: str) -> bool:
    host = (urlparse(base_url.strip()).hostname or "").lower()
    return host not in {"localhost", "127.0.0.1", "::1"}


class _KeywordOnlyEmbeddingAdapter:
    """Blocks cloud embedding calls when `AGENT_ALLOW_CLOUD_FOR_CV=false`."""

    def __init__(self, *, version: str) -> None:
        self._version = version

    @property
    def is_configured(self) -> bool:
        return False

    @property
    def version(self) -> str:
        return self._version

    async def embed_text(self, text: str) -> list[float] | None:
        _ = text
        return None

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        _ = texts
        return []


class RagMasterCvIndexer:
    """Keeps `rag_chunks` (`domain='cv'`) synchronized with Master CV changes."""

    def __init__(
        self,
        *,
        async_engine: AsyncEngine | None = None,
        chunk_store: ChunkStorePort | None = None,
        agent_settings: AgentSettings | None = None,
    ) -> None:
        settings = agent_settings if agent_settings is not None else AgentSettings()
        store: ChunkStorePort = (
            chunk_store
            if chunk_store is not None
            else (
                PostgresPgVectorChunkStore(engine=async_engine)
                if async_engine is not None
                else InMemoryChunkStore()
            )
        )
        embedder: EmbeddingPort = (
            _KeywordOnlyEmbeddingAdapter(version=settings.embedding_version)
            if _is_cloud_url(settings.embedding_base_url) and not settings.allow_cloud_for_cv
            else OpenAICompatibleEmbeddingAdapter(settings=settings)
        )
        self._indexer = RagIndexer(
            chunk_store=store,
            embedding_port=embedder,
            chunk_size=settings.chunk_size,
            chunk_overlap=settings.chunk_overlap,
        )
        self._chunk_store = store

    async def index_master_cv(self, record: MasterCvRecord) -> None:
        doc = build_master_cv_document(
            owner_id=record.owner_id,
            master_cv_id=record.id,
            title=record.title,
            content_markdown=record.content_markdown,
            source_format=record.source_format,
            source_filename=record.source_filename,
            updated_at=record.updated_at,
        )
        await self._indexer.upsert_document(doc)

    async def delete_master_cv_chunks(self, *, owner_id: UUID, master_cv_id: UUID) -> None:
        await self._chunk_store.delete_source_chunks(
            owner_id=owner_id,
            domain="cv",
            source_id=master_cv_id,
        )
