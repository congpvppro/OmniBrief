"""Pydantic HTTP request and response schemas for `/api/v1/chat/*`."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.chat.domain import ChatMessageRecord, ChatRole, ChatSessionRecord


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
