"""Stable cross-feature read-only facade and DTOs exposed by the `email` module."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.core.actor import ActorContext
from app.modules.email.domain import TopicName, TrayName
from app.modules.email.ports import EmailSummaryRecord
from app.modules.email.service import EmailService


@dataclass(frozen=True)
class EmailSummaryDTO:
    """Public summary DTO safe for cross-module readers and Phase 4 AI tools."""

    id: UUID
    gmail_message_id: str
    thread_id: str
    from_name: str
    from_email: str
    from_domain: str
    subject: str
    snippet: str
    body_clean: str
    received_at: datetime
    is_read: bool
    tray: TrayName | None
    topic: TopicName | None
    urgency: int | None
    is_handled: bool
    is_personal: float | None = None
    is_reply_to_me: bool = False


@dataclass(frozen=True)
class EmailThreadDTO:
    """Public thread DTO containing chronologically ordered sanitized emails."""

    thread_id: str
    messages: tuple[EmailSummaryDTO, ...]


class EmailFacade(Protocol):
    """Cross-module read-only protocol enforcing ActorContext at all callers (`ARC-04`)."""

    async def search_emails(
        self, *, actor: ActorContext, query: str, limit: int = 10
    ) -> list[EmailSummaryDTO]: ...

    async def get_email_thread(
        self, *, actor: ActorContext, thread_id: str
    ) -> EmailThreadDTO | None: ...


def _to_email_summary_dto(record: EmailSummaryRecord) -> EmailSummaryDTO:
    return EmailSummaryDTO(
        id=record.id,
        gmail_message_id=record.gmail_message_id,
        thread_id=record.thread_id,
        from_name=record.from_name,
        from_email=record.from_email,
        from_domain=record.from_domain,
        subject=record.subject,
        snippet=record.snippet,
        body_clean=record.body_clean,
        received_at=record.received_at,
        is_read=record.is_read,
        tray=record.tray,
        topic=record.topic,
        urgency=record.urgency,
        is_handled=record.is_handled,
        is_personal=record.is_personal,
        is_reply_to_me=record.is_reply_to_me,
    )


class EmailPublicFacade:
    """Stable adapter delegating cross-feature read operations to `EmailService`."""

    def __init__(self, service: EmailService) -> None:
        self._service = service

    async def search_emails(
        self, *, actor: ActorContext, query: str, limit: int = 10
    ) -> list[EmailSummaryDTO]:
        """Search sanitized Emails owned by `actor.user_id`."""
        bounded_limit = max(1, min(limit, 100))
        records = await self._service.search_emails(
            actor=actor, query=query.strip(), limit=bounded_limit
        )
        return [_to_email_summary_dto(item) for item in records]

    async def get_email_thread(
        self, *, actor: ActorContext, thread_id: str
    ) -> EmailThreadDTO | None:
        """Return chronological (oldest-to-newest) Emails in `thread_id` for `actor.user_id`."""
        cleaned_thread_id = thread_id.strip()
        if not cleaned_thread_id:
            return None
        records = await self._service.get_email_thread(actor=actor, thread_id=cleaned_thread_id)
        if not records:
            return None
        ordered = sorted(records, key=lambda item: (item.received_at, str(item.id)))
        return EmailThreadDTO(
            thread_id=cleaned_thread_id,
            messages=tuple(_to_email_summary_dto(item) for item in ordered),
        )
