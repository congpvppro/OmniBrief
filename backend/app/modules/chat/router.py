"""Authenticated HTTP + SSE endpoints for Phase 4 interactive Assistant (`/api/v1/chat/*`)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import StreamingResponse

from app.bootstrap import get_chat_service
from app.core.actor import ActorContext
from app.core.auth import get_verified_actor
from app.modules.chat.domain import ApprovalStatus
from app.modules.chat.schemas import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ChatMessageResponse,
    ChatSessionDetailResponse,
    ChatSessionListResponse,
    ChatSessionResponse,
    CreateChatSessionRequest,
    PendingApprovalListResponse,
    PendingApprovalResponse,
    SendChatMessageRequest,
)
from app.modules.chat.service import ChatService

router = APIRouter(prefix="/chat", tags=["chat"])


@router.get("/sessions", response_model=ChatSessionListResponse)
async def list_chat_sessions(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[ChatService, Depends(get_chat_service)],
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> ChatSessionListResponse:
    """List Assistant conversation sessions for the verified Owner."""
    sessions = await service.list_sessions(actor=actor, limit=limit, offset=offset)
    return ChatSessionListResponse(
        sessions=[ChatSessionResponse.from_record(item) for item in sessions]
    )


@router.post("/sessions", response_model=ChatSessionResponse, status_code=status.HTTP_201_CREATED)
async def create_chat_session(
    payload: CreateChatSessionRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> ChatSessionResponse:
    """Create a new Assistant conversation session."""
    created = await service.create_session(actor=actor, title=payload.title)
    return ChatSessionResponse.from_record(created)


@router.get("/sessions/{session_id}", response_model=ChatSessionDetailResponse)
async def get_chat_session(
    session_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> ChatSessionDetailResponse:
    """Retrieve one Assistant session and its persisted message/citation history."""
    session, messages = await service.get_session_detail(actor=actor, session_id=session_id)
    return ChatSessionDetailResponse(
        session=ChatSessionResponse.from_record(session),
        messages=[ChatMessageResponse.from_record(item) for item in messages],
    )


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_chat_session(
    session_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> Response:
    """Delete an Assistant conversation session owned by the verified Owner."""
    await service.delete_session(actor=actor, session_id=session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/sessions/{session_id}/messages")
async def stream_chat_message(
    session_id: UUID,
    payload: SendChatMessageRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> StreamingResponse:
    """Persist an Owner prompt and stream Assistant progress, Evidence, and tokens via SSE."""
    stream_iter = service.stream_reply(
        actor=actor,
        session_id=session_id,
        content=payload.content,
    )
    # Prime validation synchronously so 404/400 returns clean RFC 9457 JSON before SSE starts
    first_event = await anext(stream_iter, None)

    async def _sse_body() -> AsyncIterator[str]:
        if first_event is not None:
            encoded = json.dumps(first_event.data, ensure_ascii=False)
            yield f"event: {first_event.kind}\ndata: {encoded}\n\n"
        async for ev in stream_iter:
            encoded = json.dumps(ev.data, ensure_ascii=False)
            yield f"event: {ev.kind}\ndata: {encoded}\n\n"

    return StreamingResponse(
        _sse_body(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/approvals", response_model=PendingApprovalListResponse)
async def list_chat_approvals(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[ChatService, Depends(get_chat_service)],
    session_id: Annotated[UUID | None, Query()] = None,
    approval_status: Annotated[ApprovalStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> PendingApprovalListResponse:
    """List HITL Approval Requests scoped strictly to the verified Owner."""
    rows = await service.list_approvals(
        actor=actor,
        session_id=session_id,
        status=approval_status,
        limit=limit,
    )
    return PendingApprovalListResponse(
        approvals=[PendingApprovalResponse.from_record(item) for item in rows]
    )


@router.get("/approvals/{approval_id}", response_model=PendingApprovalResponse)
async def get_chat_approval(
    approval_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> PendingApprovalResponse:
    """Retrieve one Approval Request scoped strictly to the verified Owner."""
    record = await service.get_approval(actor=actor, approval_id=approval_id)
    return PendingApprovalResponse.from_record(record)


@router.post("/approvals/{approval_id}/decision", response_model=ApprovalDecisionResponse)
async def decide_chat_approval(
    approval_id: UUID,
    payload: ApprovalDecisionRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[ChatService, Depends(get_chat_service)],
) -> ApprovalDecisionResponse:
    """Approve or reject a pending HITL Approval Request with idempotent execution."""
    record, assistant_msg, idempotent_replay = await service.decide_approval(
        actor=actor,
        approval_id=approval_id,
        decision=payload.decision,
        reason=payload.reason,
        expected_args_hash=payload.expected_args_hash,
    )
    return ApprovalDecisionResponse(
        approval=PendingApprovalResponse.from_record(record),
        assistant_message=(
            ChatMessageResponse.from_record(assistant_msg) if assistant_msg is not None else None
        ),
        idempotent_replay=idempotent_replay,
    )
