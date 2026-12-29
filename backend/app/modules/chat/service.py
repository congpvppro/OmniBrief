"""Application service owned by the `chat` module (`ARC-04`, `CONF-01`)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from app.core.actor import ActorContext
from app.core.logging import log_event
from app.modules.chat.domain import (
    ApprovalStatus,
    ChatMessageRecord,
    ChatSessionRecord,
    ChatStreamEvent,
    PendingApprovalRecord,
    derive_session_title,
)
from app.modules.chat.errors import (
    ApprovalAlreadyDecidedError,
    ApprovalExpiredError,
    ApprovalHashMismatchError,
    ApprovalNotFoundError,
    ChatMessageValidationError,
    ChatSessionNotFoundError,
)
from app.modules.chat.ports import ChatAgentRunner, ChatRepository, ResumableChatAgentRunner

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
        self._approval_locks: dict[UUID, asyncio.Lock] = {}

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
                        "pending_approval": event.data.get("pending_approval"),
                        "draft_previews": event.data.get("draft_previews", []),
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

    async def list_approvals(
        self,
        *,
        actor: ActorContext,
        session_id: UUID | None = None,
        status: ApprovalStatus | None = None,
        limit: int = 50,
    ) -> list[PendingApprovalRecord]:
        return await self._repo.list_approvals(
            owner_id=actor.user_id,
            session_id=session_id,
            status=status,
            limit=limit,
        )

    async def get_approval(
        self,
        *,
        actor: ActorContext,
        approval_id: UUID,
    ) -> PendingApprovalRecord:
        record = await self._repo.get_approval(owner_id=actor.user_id, approval_id=approval_id)
        if record is None:
            raise ApprovalNotFoundError("Approval Request does not exist for this Owner.")
        return record

    async def decide_approval(
        self,
        *,
        actor: ActorContext,
        approval_id: UUID,
        decision: Literal["approve", "reject"],
        reason: str = "",
        expected_args_hash: str | None = None,
    ) -> tuple[PendingApprovalRecord, ChatMessageRecord | None, bool]:
        """Process Owner approval or rejection with strict idempotency & expiry checks."""
        lock = self._approval_locks.setdefault(approval_id, asyncio.Lock())
        async with lock:
            return await self._decide_approval_locked(
                actor=actor,
                approval_id=approval_id,
                decision=decision,
                reason=reason,
                expected_args_hash=expected_args_hash,
            )

    async def _decide_approval_locked(
        self,
        *,
        actor: ActorContext,
        approval_id: UUID,
        decision: Literal["approve", "reject"],
        reason: str = "",
        expected_args_hash: str | None = None,
    ) -> tuple[PendingApprovalRecord, ChatMessageRecord | None, bool]:
        now = datetime.now(UTC)
        record = await self.get_approval(actor=actor, approval_id=approval_id)

        if expected_args_hash and record.args_hash != expected_args_hash.strip():
            raise ApprovalHashMismatchError(
                "Approval Request parameters changed since preview (`args_hash` mismatch)."
            )

        if record.status == "executed":
            if decision == "approve":
                return record, None, True
            raise ApprovalAlreadyDecidedError("Approval Request was already executed.")

        if record.status in {"rejected", "failed", "approved"}:
            raise ApprovalAlreadyDecidedError(
                f"Approval Request is already in terminal/active state `{record.status}`."
            )

        if record.status == "expired" or record.expires_at <= now:
            if record.status == "pending":
                await self._repo.mark_approval_expired(
                    owner_id=actor.user_id, approval_id=approval_id, now=now
                )
            raise ApprovalExpiredError(
                "Approval Request expired. Please ask the Assistant to prepare a new request."
            )

        if decision == "reject":
            updated = await self._repo.mark_approval_rejected(
                owner_id=actor.user_id,
                approval_id=approval_id,
                reason=reason.strip(),
                now=now,
            )
            if updated is None:
                raise ApprovalAlreadyDecidedError(
                    "Approval Request was already decided or expired concurrently."
                )
            answer = "Yêu cầu thao tác Email đã bị hủy theo quyết định của Owner."
            route_trace: object = []
            if isinstance(self._runner, ResumableChatAgentRunner):
                try:
                    resumed = await self._runner.resume_approval(
                        actor=actor,
                        session_id=record.session_id,
                        approval_id=approval_id,
                        decision="reject",
                        reason=reason.strip() or "Owner declined the Approval Request.",
                    )
                    raw_ans = resumed.get("answer")
                    if isinstance(raw_ans, str) and raw_ans.strip():
                        answer = raw_ans.strip()
                    route_trace = resumed.get("route_trace", [])
                except Exception as exc:
                    log_event(
                        logger,
                        logging.WARNING,
                        "approval_reject_resume_skipped",
                        approval_id=str(approval_id),
                        error_type=type(exc).__name__,
                    )
            saved_msg = await self._repo.append_message(
                owner_id=actor.user_id,
                session_id=record.session_id,
                role="assistant",
                content=answer,
                evidence=(),
                metadata={
                    "approval_id": str(approval_id),
                    "approval_status": "rejected",
                    "route_trace": route_trace,
                },
                now=datetime.now(UTC),
            )
            return updated, saved_msg, False

        if not isinstance(self._runner, ResumableChatAgentRunner):
            raise RuntimeError("Configured chat runner does not support HITL approval resume.")

        resumed = await self._runner.resume_approval(
            actor=actor,
            session_id=record.session_id,
            approval_id=approval_id,
            decision="approve",
            reason=reason.strip(),
        )
        updated = await self.get_approval(actor=actor, approval_id=approval_id)
        raw_ev = resumed.get("evidence")
        evidence_list = (
            [dict(item) for item in raw_ev if isinstance(item, dict)]
            if isinstance(raw_ev, list)
            else []
        )
        raw_ans = resumed.get("answer")
        if isinstance(raw_ans, str) and raw_ans.strip():
            answer = raw_ans.strip()
        elif updated.status == "executed":
            answer = f"Đã thực thi thành công `{updated.tool_name}` sau khi được duyệt."
        else:
            answer = updated.error_detail or (
                f"Không thể hoàn tất `{updated.tool_name}` (trạng thái `{updated.status}`)."
            )

        saved_msg = await self._repo.append_message(
            owner_id=actor.user_id,
            session_id=record.session_id,
            role="assistant",
            content=answer,
            evidence=evidence_list,
            metadata={
                "approval_id": str(approval_id),
                "approval_status": updated.status,
                "route_trace": resumed.get("route_trace", []),
                "tool_calls": [updated.tool_name],
            },
            now=datetime.now(UTC),
        )
        return updated, saved_msg, False
