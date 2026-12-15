"""Thin standalone FastAPI server exposing `/health` and `/chat` for isolated dev/eval."""

from __future__ import annotations

import secrets
from typing import Any
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from agent.contracts.actor import AgentActor
from agent.workflows.graph import AssistantRuntime

_DEFAULT_DEV_ACTOR = AgentActor(
    user_id=UUID("00000000-0000-0000-0000-000000000001"),
    email="owner@omnibrief.local",
    auth_mode="dev_auto_login",
)


class DevChatRequest(BaseModel):
    """Standalone dev chat request payload (actor is bound server-side)."""

    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=4000)


def create_agent_dev_app(
    *,
    runtime: AssistantRuntime | None = None,
    dev_actor: AgentActor | None = None,
    dev_bearer_token: str | None = None,
) -> FastAPI:
    """Create a minimal FastAPI dev server around an injected `AssistantRuntime` (`SEC-01`)."""
    app = FastAPI(title="OmniBrief Agent Dev Runtime", version="0.1.0")
    bound_actor = dev_actor if dev_actor is not None else _DEFAULT_DEV_ACTOR

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok", "runtime": "configured" if runtime is not None else "unwired"}

    @app.post("/chat")
    async def chat(
        payload: DevChatRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        if dev_bearer_token is not None:
            expected = f"Bearer {dev_bearer_token}"
            if authorization is None or not secrets.compare_digest(authorization, expected):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Valid dev bearer token is required.",
                )
        if runtime is None:
            return {"status": "unwired", "answer": "AssistantRuntime is not injected."}
        result = await runtime.invoke_turn(
            actor=bound_actor,
            session_id=payload.session_id,
            user_message=payload.message,
        )
        return {
            "status": "ok",
            "session_id": result.session_id,
            "answer": result.answer,
            "evidence": result.evidence,
            "missing_info": result.missing_info,
            "route_trace": result.route_trace,
            "tool_calls": result.tool_calls,
        }

    return app
