"""External MCP tool integration port (`ADR-0010`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from uuid import UUID

McpToolRiskLevel = Literal["read", "reversible_write", "high_impact"]


@dataclass(frozen=True)
class McpToolSpec:
    """Declarative metadata for a tool exposed by an external MCP server."""

    server_name: str
    tool_name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)
    risk_level: McpToolRiskLevel = "read"


class McpClientPort(Protocol):
    """Port for discovering and invoking external MCP server tools safely."""

    async def list_tools(self) -> list[McpToolSpec]: ...

    async def call_tool(
        self,
        *,
        owner_id: UUID,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]: ...
