"""Incremental LlamaIndex RAG indexer hook for Master CV (`domain='cv'`)."""

from __future__ import annotations

from uuid import UUID

from agent.config import AgentSettings
from agent.contracts.rag import ChunkStorePort
from agent.models.embedding import OpenAICompatibleEmbeddingAdapter
from agent.rag.index import InMemoryChunkStore, PostgresPgVectorChunkStore, RagIndexer
from agent.rag.ingestion import build_master_cv_document
from sqlalchemy.ext.asyncio import AsyncEngine

from app.modules.cv.domain import MasterCvRecord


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
        embedder = OpenAICompatibleEmbeddingAdapter(settings=settings)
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
