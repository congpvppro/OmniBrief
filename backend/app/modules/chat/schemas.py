"""Pydantic HTTP request and response schemas for `/api/v1/chat/*`."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.chat.domain import (
    ApprovalStatus,
    ChatMessageRecord,
    ChatRole,
    ChatSessionRecord,
    PendingApprovalRecord,
)


class CreateChatSessionRequest(BaseModel):
    """Payload to create a new Assistant conversation session."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="New conversation", min_length=1, max_length=120)


class SendChatMessageRequest(BaseModel):
    """Payload for sending an Owner prompt to the Assistant SSE endpoint."""

    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=4000)


class ChatSessionResponse(BaseModel):
    """Serialized Assistant conversation summary."""

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, record: ChatSessionRecord) -> ChatSessionResponse:
        return cls(
            id=record.id,
            title=record.title,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


class ChatSessionListResponse(BaseModel):
    """List of Assistant sessions owned by the authenticated Owner."""

    sessions: list[ChatSessionResponse]


class ChatMessageResponse(BaseModel):
    """Serialized persisted Assistant or Owner message."""

    id: UUID
    session_id: UUID
    role: ChatRole
    content: str
    evidence: list[dict[str, object]]
    metadata: dict[str, object]
    created_at: datetime

    @classmethod
    def from_record(cls, record: ChatMessageRecord) -> ChatMessageResponse:
        return cls(
            id=record.id,
            session_id=record.session_id,
            role=record.role,
            content=record.content,
            evidence=list(record.evidence),
            metadata=dict(record.metadata),
            created_at=record.created_at,
        )


class ChatSessionDetailResponse(BaseModel):
    """Session header paired with its ordered message history."""

    session: ChatSessionResponse
    messages: list[ChatMessageResponse]


class PendingApprovalResponse(BaseModel):
    """Serialized HITL Approval Request card shown to the Owner."""

    id: UUID
    session_id: UUID
    tool_name: str
    args_hash: str
    preview: dict[str, object]
    target_version: str | None
    status: ApprovalStatus
    expires_at: datetime
    decided_at: datetime | None
    executed_at: datetime | None
    execution_result: dict[str, object] | None
    error_detail: str | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, record: PendingApprovalRecord) -> PendingApprovalResponse:
        return cls(
            id=record.id,
            session_id=record.session_id,
            tool_name=record.tool_name,
            args_hash=record.args_hash,
            preview=dict(record.preview),
            target_version=record.target_version,
            status=record.status,
            expires_at=record.expires_at,
            decided_at=record.decided_at,
            executed_at=record.executed_at,
            execution_result=(
                dict(record.execution_result) if record.execution_result is not None else None
            ),
            error_detail=record.error_detail,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


class PendingApprovalListResponse(BaseModel):
    """List of Approval Requests scoped by the verified Owner."""

    approvals: list[PendingApprovalResponse]


class ApprovalDecisionRequest(BaseModel):
    """Owner decision payload to approve or reject an interrupted high-impact tool call."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]
    reason: str = Field(default="", max_length=300)
    expected_args_hash: str | None = Field(default=None, max_length=64)


class ApprovalDecisionResponse(BaseModel):
    """Result returned after approving, rejecting, or replaying an Approval Request."""

    approval: PendingApprovalResponse
    assistant_message: ChatMessageResponse | None = None
    idempotent_replay: bool = False
