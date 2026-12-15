"""LangGraph `@tool` adapters and external MCP registry for `agent/`."""

from __future__ import annotations

from agent.tools.cv import build_cv_tools
from agent.tools.email import build_email_read_tools
from agent.tools.jobs import build_jobs_tools
from agent.tools.mcp.registry import McpToolAdapter, NullMcpClient
from agent.tools.news import build_news_tools
from agent.tools.rag.llamaindex_tool import (
    EvidenceItemOutput,
    RagSearchInput,
    RagSearchOutput,
    build_rag_search_tool,
    to_openai_tool_schema,
)
from agent.tools.search.web_search import (
    HttpTavilyClient,
    TavilyWebSearchInput,
    build_tavily_web_search_tool,
)

__all__ = [
    "EvidenceItemOutput",
    "HttpTavilyClient",
    "McpToolAdapter",
    "NullMcpClient",
    "RagSearchInput",
    "RagSearchOutput",
    "TavilyWebSearchInput",
    "build_cv_tools",
    "build_email_read_tools",
    "build_jobs_tools",
    "build_news_tools",
    "build_rag_search_tool",
    "build_tavily_web_search_tool",
    "to_openai_tool_schema",
]
