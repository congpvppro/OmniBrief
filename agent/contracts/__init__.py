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
from agent.contracts.tools import (
    EmailItem,
    EmailReadPort,
    EmailThreadItem,
    JobDetailItem,
    JobItem,
    JobsPort,
    NewsArticleFull,
    NewsArticleItem,
    NewsPort,
    TrendingRepoItem,
    WebSearchHit,
    WebSearchPort,
)

__all__ = [
    "AgentActor",
    "ChatModelPort",
    "ChatModelResponse",
    "ChunkRecord",
    "ChunkStorePort",
    "CorpusDomain",
    "EmailItem",
    "EmailReadPort",
    "EmailThreadItem",
    "EmbeddingPort",
    "EvidenceReference",
    "IndexSyncResult",
    "JobDetailItem",
    "JobItem",
    "JobsPort",
    "McpClientPort",
    "McpToolRiskLevel",
    "McpToolSpec",
    "NewsArticleFull",
    "NewsArticleItem",
    "NewsPort",
    "RagFilters",
    "RagQueryResult",
    "SourceDocument",
    "SourceLifecyclePort",
    "ToolCallRequest",
    "TrendingRepoItem",
    "WebSearchHit",
    "WebSearchPort",
    "compute_content_hash",
]
