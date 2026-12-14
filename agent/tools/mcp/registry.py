"""External MCP client registry wrapping remote tools with ActorContext & risk tags."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import UUID

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from agent.contracts.actor import AgentActor
from agent.contracts.mcp import McpClientPort, McpToolSpec
from agent.observability.tracing import LangSmithTracer


class McpInvokeInput(BaseModel):
    """Generic validated payload envelope passed to an external MCP tool."""

    model_config = ConfigDict(extra="forbid")

    payload: dict[str, Any] = Field(
        default_factory=dict,
        description="JSON arguments forwarded to the target external MCP tool.",
    )


class NullMcpClient:
    """No-op MCP client used when no external MCP servers are configured."""

    async def list_tools(self) -> list[McpToolSpec]:
        return []

    async def call_tool(
        self,
        *,
        owner_id: UUID,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        _ = (owner_id, server_name, tool_name, arguments)
        return {"ok": False, "error": "No external MCP server is configured."}


def _validate_against_input_schema(
    args: dict[str, Any],
    input_schema: dict[str, Any],
) -> str | None:
    if not input_schema:
        return None
    required = input_schema.get("required")
    if isinstance(required, list):
        missing = [str(key) for key in required if key not in args]
        if missing:
            return f"Missing required MCP argument(s): {', '.join(missing)}."
    props = input_schema.get("properties")
    if isinstance(props, dict) and props:
        allowed_keys = set(props.keys())
        unknown = sorted(set(args.keys()) - allowed_keys)
        if unknown and input_schema.get("additionalProperties", False) is False:
            return f"Unexpected MCP argument(s): {', '.join(unknown)}."
    return None


class McpToolAdapter:
    """Adapts explicitly allowlisted external `McpClientPort` tools into LangGraph tools."""

    def __init__(
        self,
        *,
        client: McpClientPort,
        tracer: LangSmithTracer | None = None,
        timeout_seconds: float = 15.0,
        max_result_chars: int = 16_000,
    ) -> None:
        self._client = client
        self._tracer = tracer or LangSmithTracer()
        self._timeout_seconds = timeout_seconds
        self._max_result_chars = max_result_chars

    async def build_tools(
        self,
        *,
        actor: AgentActor,
        allowed_tools: set[tuple[str, str]] | None = None,
    ) -> list[StructuredTool]:
        """Discover MCP tools using a default-deny `(server_name, tool_name)` allowlist."""
        if not allowed_tools:
            return []
        specs = await self._client.list_tools()
        wrapped: list[StructuredTool] = []
        for spec in specs:
            if (spec.server_name, spec.tool_name) not in allowed_tools:
                continue
            wrapped.append(self._wrap_spec(spec=spec, actor=actor))
        return wrapped

    def _wrap_spec(self, *, spec: McpToolSpec, actor: AgentActor) -> StructuredTool:
        full_name = f"mcp__{spec.server_name}__{spec.tool_name}"

        async def _invoke(payload: dict[str, Any] | None = None) -> str:
            if not actor.is_valid():
                return json.dumps({"ok": False, "error": "Unauthorized actor context."})

            args = dict(payload or {})
            schema_error = _validate_against_input_schema(args, spec.input_schema)
            if schema_error is not None:
                return json.dumps({"ok": False, "error": schema_error})

            async with self._tracer.trace_span(
                name=f"tool.{full_name}",
                run_type="tool",
                inputs={"tool_name": full_name, "server": spec.server_name, "arguments": args},
            ) as span:
                try:
                    raw = await asyncio.wait_for(
                        self._client.call_tool(
                            owner_id=actor.user_id,
                            server_name=spec.server_name,
                            tool_name=spec.tool_name,
                            arguments=args,
                        ),
                        timeout=self._timeout_seconds,
                    )
                except TimeoutError:
                    span.set_error("TimeoutError")
                    err_payload = {"ok": False, "error": "External MCP tool timed out."}
                    span.set_outputs(err_payload)
                    return json.dumps(err_payload)
                except Exception as exc:
                    span.set_error(type(exc).__name__)
                    err_payload = {"ok": False, "error": "External MCP tool invocation failed."}
                    span.set_outputs(err_payload)
                    return json.dumps(err_payload)

                serialized = json.dumps(raw, ensure_ascii=False)
                if len(serialized) > self._max_result_chars:
                    serialized = json.dumps(
                        {
                            "ok": True,
                            "truncated": True,
                            "preview": serialized[: self._max_result_chars],
                        },
                        ensure_ascii=False,
                    )
                span.set_outputs({"ok": True, "result": raw})
                return serialized

        return StructuredTool.from_function(
            coroutine=_invoke,
            name=full_name,
            description=spec.description,
            args_schema=McpInvokeInput,
            metadata={"risk_level": spec.risk_level, "mcp_server": spec.server_name},
        )
