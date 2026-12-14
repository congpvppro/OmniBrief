"""Typed Protocol ports and DTOs decoupling `agent/` from backend internals (`ADR-0010`)."""

from __future__ import annotations

from agent.contracts.actor import AgentActor
from agent.contracts.mcp import McpClientPort, McpToolRiskLevel, McpToolSpec
from agent.contracts.rag import (
    ChatModelPort,
    ChatModelResponse,
    ChunkRecord,
    ChunkStorePort,
    CorpusDomain,
    EmbeddingPort,
    EvidenceReference,
    IndexSyncResult,
    RagFilters,
    RagQueryResult,
    SourceDocument,
    SourceLifecyclePort,
    ToolCallRequest,
    compute_content_hash,
)

__all__ = [
    "AgentActor",
    "ChatModelPort",
    "ChatModelResponse",
    "ChunkRecord",
    "ChunkStorePort",
    "CorpusDomain",
    "EmbeddingPort",
    "EvidenceReference",
    "IndexSyncResult",
    "McpClientPort",
    "McpToolRiskLevel",
    "McpToolSpec",
    "RagFilters",
    "RagQueryResult",
    "SourceDocument",
    "SourceLifecyclePort",
    "ToolCallRequest",
    "compute_content_hash",
]
