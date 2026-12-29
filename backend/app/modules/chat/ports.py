"""Persistence and agent-runtime Protocol ports for the `chat` module."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.core.actor import ActorContext
from app.modules.chat.domain import ChatMessageRecord, ChatRole, ChatSessionRecord, ChatStreamEvent


class ChatRepository(Protocol):
    """Owner-scoped repository managing chat sessions and messages."""

    async def list_sessions(
        self, *, owner_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[ChatSessionRecord]: ...

    async def create_session(
        self, *, owner_id: UUID, title: str, now: datetime
    ) -> ChatSessionRecord: ...

    async def get_session(
        self, *, owner_id: UUID, session_id: UUID
    ) -> ChatSessionRecord | None: ...

    async def update_session_meta(
        self, *, owner_id: UUID, session_id: UUID, title: str | None, updated_at: datetime
    ) -> ChatSessionRecord | None: ...

    async def delete_session(self, *, owner_id: UUID, session_id: UUID) -> bool: ...

    async def list_messages(
        self, *, owner_id: UUID, session_id: UUID, limit: int = 200
    ) -> list[ChatMessageRecord]: ...

    async def append_message(
        self,
        *,
        owner_id: UUID,
        session_id: UUID,
        role: ChatRole,
        content: str,
        evidence: Sequence[Mapping[str, object]],
        metadata: Mapping[str, object],
        now: datetime,
    ) -> ChatMessageRecord: ...


class ChatAgentRunner(Protocol):
    """Port running an Assistant conversation turn and streaming progress + citations."""

    def stream_turn(
        self,
        *,
        actor: ActorContext,
        session_id: UUID,
        user_message: str,
    ) -> AsyncIterator[ChatStreamEvent]: ...
