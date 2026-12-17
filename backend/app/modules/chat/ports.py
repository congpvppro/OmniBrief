"""Persistence and agent-runtime Protocol ports for the `chat` module."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID

from app.core.actor import ActorContext
from app.modules.chat.domain import (
    ApprovalClaimOutcome,
    ApprovalStatus,
    ChatMessageRecord,
    ChatRole,
    ChatSessionRecord,
    ChatStreamEvent,
    PendingApprovalRecord,
)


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

    async def create_or_get_pending_approval(
        self,
        *,
        owner_id: UUID,
        session_id: UUID,
        run_id: str,
        thread_id: str,
        tool_name: str,
        args: Mapping[str, object],
        args_hash: str,
        preview: Mapping[str, object],
        target_version: str | None,
        idempotency_key: str,
        expires_at: datetime,
        now: datetime,
    ) -> PendingApprovalRecord: ...

    async def get_approval(
        self, *, owner_id: UUID, approval_id: UUID
    ) -> PendingApprovalRecord | None: ...

    async def get_approval_by_idempotency_key(
        self, *, owner_id: UUID, idempotency_key: str
    ) -> PendingApprovalRecord | None: ...

    async def list_approvals(
        self,
        *,
        owner_id: UUID,
        session_id: UUID | None = None,
        status: ApprovalStatus | None = None,
        limit: int = 50,
    ) -> list[PendingApprovalRecord]: ...

    async def claim_approval_for_execution(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        expected_args_hash: str,
        now: datetime,
    ) -> ApprovalClaimOutcome | None: ...

    async def mark_approval_executed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        result: Mapping[str, object],
        now: datetime,
    ) -> PendingApprovalRecord | None: ...

    async def mark_approval_failed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        error_detail: str,
        now: datetime,
    ) -> PendingApprovalRecord | None: ...

    async def mark_approval_rejected(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        reason: str,
        now: datetime,
    ) -> PendingApprovalRecord | None: ...

    async def mark_approval_expired(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        now: datetime,
    ) -> PendingApprovalRecord | None: ...


class ChatAgentRunner(Protocol):
    """Port running an Assistant conversation turn and streaming progress + citations."""

    def stream_turn(
        self,
        *,
        actor: ActorContext,
        session_id: UUID,
        user_message: str,
    ) -> AsyncIterator[ChatStreamEvent]: ...


@runtime_checkable
class ResumableChatAgentRunner(ChatAgentRunner, Protocol):
    """Extended agent runner supporting HITL Approval Request resume (`Command(resume=...)`)."""

    async def resume_approval(
        self,
        *,
        actor: ActorContext,
        session_id: UUID,
        approval_id: UUID,
        decision: Literal["approve", "reject"],
        reason: str = "",
    ) -> dict[str, object]: ...
