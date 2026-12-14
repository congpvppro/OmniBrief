"""External MCP tool integration seam (`ADR-0010`)."""

from __future__ import annotations

from agent.tools.mcp.registry import McpToolAdapter, NullMcpClient

__all__ = ["McpToolAdapter", "NullMcpClient"]
