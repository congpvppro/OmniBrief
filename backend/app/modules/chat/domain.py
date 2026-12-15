"""Pure domain types and helpers owned strictly by the `chat` module (`ARC-03`)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

ChatRole = Literal["user", "assistant"]
ChatStreamEventKind = Literal["status", "tool_call", "evidence", "token", "done", "error"]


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
