"""Pure domain types and helpers owned strictly by the `chat` module (`ARC-03`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

ChatRole = Literal["user", "assistant"]
ChatStreamEventKind = Literal[
    "status",
    "tool_call",
    "evidence",
    "draft_preview",
    "approval_required",
    "token",
    "done",
    "error",
]
ApprovalStatus = Literal["pending", "approved", "rejected", "expired", "executed", "failed"]
ApprovalToolName = Literal["send_email", "delete_email"]


def derive_session_title(message_text: str, *, max_length: int = 64) -> str:
    """Derive a concise session title from the first Owner prompt."""
    collapsed = " ".join(message_text.strip().split())
    if not collapsed:
        return "New conversation"
    if len(collapsed) <= max_length:
        return collapsed
    return f"{collapsed[: max_length - 1].rstrip()}…"


@dataclass(frozen=True)
class ChatSessionRecord:
    """Persisted Assistant conversation metadata scoped by `owner_id`."""

    id: UUID
    owner_id: UUID
    title: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ChatMessageRecord:
    """Persisted Assistant chat message with attached Evidence References."""

    id: UUID
    session_id: UUID
    owner_id: UUID
    role: ChatRole
    content: str
    evidence: tuple[dict[str, object], ...] = ()
    metadata: dict[str, object] = field(default_factory=dict)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class ChatStreamEvent:
    """Streaming event emitted by the chat runtime during an Assistant turn."""

    kind: ChatStreamEventKind
    data: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class PendingApprovalRecord:
    """Persisted HITL Approval Request scoped strictly by `owner_id`."""

    id: UUID
    owner_id: UUID
    session_id: UUID
    run_id: str
    thread_id: str
    tool_name: str
    args: dict[str, object]
    args_hash: str
    preview: dict[str, object]
    target_version: str | None
    idempotency_key: str
    status: ApprovalStatus
    expires_at: datetime
    decided_at: datetime | None = None
    executed_at: datetime | None = None
    execution_result: dict[str, object] | None = None
    error_detail: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class ApprovalClaimOutcome:
    """Result of atomically attempting to claim a pending approval for execution."""

    approval: PendingApprovalRecord
    should_execute: bool
    reason: str = ""
