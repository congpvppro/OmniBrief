"""Application service owned by the `chat` module (`ARC-04`, `CONF-01`)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from app.core.actor import ActorContext
from app.core.logging import log_event
from app.modules.chat.domain import (
    ChatMessageRecord,
    ChatSessionRecord,
    ChatStreamEvent,
    derive_session_title,
)
from app.modules.chat.errors import ChatMessageValidationError, ChatSessionNotFoundError
from app.modules.chat.ports import ChatAgentRunner, ChatRepository

logger = logging.getLogger("omnibrief.chat")


@dataclass(frozen=True)
class ChatServiceConfig:
    """Scoped settings injected into `ChatService` (`CONF-01`)."""

    max_sessions: int = 100
    max_messages_per_session: int = 200


class ChatService:
    """Authoritative application service managing chat sessions, history, and streaming."""

    def __init__(
        self,
        *,
        repository: ChatRepository,
        agent_runner: ChatAgentRunner,
        config: ChatServiceConfig | None = None,
    ) -> None:
        self._repo = repository
        self._runner = agent_runner
        self._config = config or ChatServiceConfig()

    async def list_sessions(
        self, *, actor: ActorContext, limit: int = 50, offset: int = 0
    ) -> list[ChatSessionRecord]:
        return await self._repo.list_sessions(
            owner_id=actor.user_id,
            limit=min(limit, self._config.max_sessions),
            offset=offset,
        )

    async def create_session(self, *, actor: ActorContext, title: str) -> ChatSessionRecord:
        now = datetime.now(UTC)
        clean_title = title.strip() or "New conversation"
        return await self._repo.create_session(
            owner_id=actor.user_id,
            title=clean_title,
            now=now,
        )

    async def get_session_detail(
        self, *, actor: ActorContext, session_id: UUID
    ) -> tuple[ChatSessionRecord, list[ChatMessageRecord]]:
        session = await self._repo.get_session(owner_id=actor.user_id, session_id=session_id)
        if session is None:
            raise ChatSessionNotFoundError("Chat session does not exist for this Owner.")
        messages = await self._repo.list_messages(
            owner_id=actor.user_id,
            session_id=session_id,
            limit=self._config.max_messages_per_session,
        )
        return session, messages

    async def delete_session(self, *, actor: ActorContext, session_id: UUID) -> None:
        deleted = await self._repo.delete_session(owner_id=actor.user_id, session_id=session_id)
        if not deleted:
            raise ChatSessionNotFoundError("Chat session does not exist for this Owner.")

    async def stream_reply(
        self,
        *,
        actor: ActorContext,
        session_id: UUID,
        content: str,
    ) -> AsyncIterator[ChatStreamEvent]:
        """Validate session, persist Owner prompt, stream Assistant events, and persist reply."""
        session = await self._repo.get_session(owner_id=actor.user_id, session_id=session_id)
        if session is None:
            raise ChatSessionNotFoundError("Chat session does not exist for this Owner.")

        cleaned = content.strip()
        if not cleaned:
            raise ChatMessageValidationError("Message content must not be empty.")

        now = datetime.now(UTC)
        if session.title == "New conversation":
            await self._repo.update_session_meta(
                owner_id=actor.user_id,
                session_id=session_id,
                title=derive_session_title(cleaned),
                updated_at=now,
            )

        await self._repo.append_message(
            owner_id=actor.user_id,
            session_id=session_id,
            role="user",
            content=cleaned,
            evidence=(),
            metadata={},
            now=now,
        )

        final_answer = ""
        final_evidence: list[dict[str, object]] = []
        final_meta: dict[str, object] = {}

        try:
            async for event in self._runner.stream_turn(
                actor=actor,
                session_id=session_id,
                user_message=cleaned,
            ):
                if event.kind == "done":
                    raw_ans = event.data.get("answer")
                    final_answer = raw_ans if isinstance(raw_ans, str) else ""
                    raw_ev = event.data.get("evidence")
                    if isinstance(raw_ev, list):
                        final_evidence = [dict(item) for item in raw_ev if isinstance(item, dict)]
                    final_meta = {
                        "missing_info": event.data.get("missing_info", []),
                        "route_trace": event.data.get("route_trace", []),
                        "tool_calls": event.data.get("tool_calls", []),
                    }
                    saved_msg = await self._repo.append_message(
                        owner_id=actor.user_id,
                        session_id=session_id,
                        role="assistant",
                        content=final_answer,
                        evidence=final_evidence,
                        metadata=final_meta,
                        now=datetime.now(UTC),
                    )
                    done_data = dict(event.data)
                    done_data["message_id"] = str(saved_msg.id)
                    yield ChatStreamEvent(kind="done", data=done_data)
                else:
                    yield event
        except Exception as exc:
            log_event(
                logger,
                logging.ERROR,
                "chat_stream_failed",
                session_id=str(session_id),
                error_type=type(exc).__name__,
            )
            yield ChatStreamEvent(
                kind="error",
                data={
                    "code": "ASSISTANT_STREAM_FAILED",
                    "detail": "Assistant temporarily failed to process this request.",
                },
            )
