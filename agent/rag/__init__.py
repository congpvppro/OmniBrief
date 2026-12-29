"""LlamaIndex RAG ingestion, indexing, and deep `OmniBriefQueryEngine` for `agent/`."""

from __future__ import annotations

from agent.rag.index import InMemoryChunkStore, PostgresPgVectorChunkStore, RagIndexer
from agent.rag.ingestion import (
    build_email_document,
    build_job_document,
    build_master_cv_document,
    build_news_document,
    split_source_document,
)
from agent.rag.intent import IntentClassification, IntentRouter
from agent.rag.query_engine import OmniBriefQueryEngine

__all__ = [
    "InMemoryChunkStore",
    "IntentClassification",
    "IntentRouter",
    "OmniBriefQueryEngine",
    "PostgresPgVectorChunkStore",
    "RagIndexer",
    "build_email_document",
    "build_job_document",
    "build_master_cv_document",
    "build_news_document",
    "split_source_document",
]
