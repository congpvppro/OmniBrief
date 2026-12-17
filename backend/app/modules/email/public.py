"""Stable cross-feature read-only facade and DTOs exposed by the `email` module."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.core.actor import ActorContext
from app.modules.email.domain import (
    EmailActionAuditStatus,
    EmailActionType,
    TopicName,
    TrayName,
)
from app.modules.email.ports import (
    DraftUpdatePreviewRecord,
    EmailActionAuditRecord,
    EmailLabelActionResult,
    EmailSummaryRecord,
    GmailDraftRecord,
    GmailSentMessageRecord,
    GmailTrashedMessageRecord,
)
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


@dataclass(frozen=True)
class EmailWriteCapabilityDTO:
    """Public Gmail write permission snapshot."""

    status: str
    can_write: bool
    can_compose: bool
    can_modify: bool
    scopes: tuple[str, ...]
    write_scope_notice: str | None


@dataclass(frozen=True)
class GmailDraftDTO:
    """Public live Gmail Draft DTO."""

    draft_id: str
    message_id: str
    thread_id: str | None
    to_emails: tuple[str, ...]
    cc_emails: tuple[str, ...]
    bcc_emails: tuple[str, ...]
    subject: str
    body_text: str
    version_token: str
    updated_at: datetime


@dataclass(frozen=True)
class DraftUpdatePreviewDTO:
    """Public preview diff DTO for updating an existing Gmail Draft."""

    draft_id: str
    thread_id: str | None
    base_version: str
    to_emails: tuple[str, ...]
    cc_emails: tuple[str, ...]
    bcc_emails: tuple[str, ...]
    current_subject: str
    proposed_subject: str
    current_body: str
    proposed_body: str


@dataclass(frozen=True)
class GmailSentMessageDTO:
    """Public sent Gmail message DTO returned by approved `send_email`."""

    gmail_message_id: str
    thread_id: str
    label_ids: tuple[str, ...]
    reconciled: bool


@dataclass(frozen=True)
class EmailLabelActionDTO:
    """Public Gmail label/archive mutation result DTO."""

    email_id: UUID | None
    gmail_message_id: str
    thread_id: str | None
    added_labels: tuple[str, ...]
    removed_labels: tuple[str, ...]
    current_labels: tuple[str, ...]
    archived: bool
    audit_id: UUID


@dataclass(frozen=True)
class GmailTrashedMessageDTO:
    """Public trashed Gmail message DTO returned by approved `delete_email` (Trash only)."""

    gmail_message_id: str
    thread_id: str | None
    label_ids: tuple[str, ...]


@dataclass(frozen=True)
class EmailActionAuditDTO:
    """Public safe audit entry DTO."""

    id: UUID
    action_type: EmailActionType
    target_email_id: UUID | None
    gmail_message_id: str | None
    gmail_draft_id: str | None
    thread_id: str | None
    approval_id: UUID | None
    status: EmailActionAuditStatus
    safe_summary: dict[str, object]
    trace_id: str | None
    created_at: datetime


class EmailFacade(Protocol):
    """Cross-module protocol enforcing `ActorContext` at all callers (`ARC-04`)."""

    async def search_emails(
        self, *, actor: ActorContext, query: str, limit: int = 10
    ) -> list[EmailSummaryDTO]: ...

    async def get_email_thread(
        self, *, actor: ActorContext, thread_id: str
    ) -> EmailThreadDTO | None: ...

    async def get_write_capability(self, *, actor: ActorContext) -> EmailWriteCapabilityDTO: ...

    async def get_email_for_action(
        self, *, actor: ActorContext, email_id_or_gmail_id: str
    ) -> EmailSummaryDTO: ...

    async def create_draft(
        self,
        *,
        actor: ActorContext,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> GmailDraftDTO: ...

    async def get_draft(self, *, actor: ActorContext, draft_id: str) -> GmailDraftDTO: ...

    async def preview_draft_update(
        self,
        *,
        actor: ActorContext,
        draft_id: str,
        to_emails: Sequence[str] | None = None,
        subject: str | None = None,
        body_text: str | None = None,
        thread_id: str | None = None,
        cc_emails: Sequence[str] | None = None,
        bcc_emails: Sequence[str] | None = None,
    ) -> DraftUpdatePreviewDTO: ...

    async def apply_draft_update(
        self,
        *,
        actor: ActorContext,
        draft_id: str,
        expected_version: str,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> GmailDraftDTO: ...

    async def send_email_approved(
        self,
        *,
        actor: ActorContext,
        approval_id: UUID,
        idempotency_key: str,
        draft_id: str | None = None,
        expected_draft_version: str | None = None,
        to_emails: Sequence[str] = (),
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
        subject: str = "",
        body_text: str = "",
        thread_id: str | None = None,
    ) -> GmailSentMessageDTO: ...

    async def label_or_archive_email(
        self,
        *,
        actor: ActorContext,
        email_id_or_gmail_id: str,
        add_labels: Sequence[str] = (),
        remove_labels: Sequence[str] = (),
        archive: bool = False,
    ) -> EmailLabelActionDTO: ...

    async def trash_email_approved(
        self,
        *,
        actor: ActorContext,
        approval_id: UUID,
        email_id_or_gmail_id: str,
    ) -> GmailTrashedMessageDTO: ...

    async def list_action_audits(
        self, *, actor: ActorContext, limit: int = 50
    ) -> list[EmailActionAuditDTO]: ...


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


def _to_draft_dto(record: GmailDraftRecord) -> GmailDraftDTO:
    return GmailDraftDTO(
        draft_id=record.draft_id,
        message_id=record.message_id,
        thread_id=record.thread_id,
        to_emails=record.to_emails,
        cc_emails=record.cc_emails,
        bcc_emails=record.bcc_emails,
        subject=record.subject,
        body_text=record.body_text,
        version_token=record.version_token,
        updated_at=record.updated_at,
    )


def _to_draft_preview_dto(record: DraftUpdatePreviewRecord) -> DraftUpdatePreviewDTO:
    return DraftUpdatePreviewDTO(
        draft_id=record.draft_id,
        thread_id=record.thread_id,
        base_version=record.base_version,
        to_emails=record.to_emails,
        cc_emails=record.cc_emails,
        bcc_emails=record.bcc_emails,
        current_subject=record.current_subject,
        proposed_subject=record.proposed_subject,
        current_body=record.current_body,
        proposed_body=record.proposed_body,
    )


def _to_sent_dto(record: GmailSentMessageRecord) -> GmailSentMessageDTO:
    return GmailSentMessageDTO(
        gmail_message_id=record.gmail_message_id,
        thread_id=record.thread_id,
        label_ids=record.label_ids,
        reconciled=record.reconciled,
    )


def _to_label_action_dto(record: EmailLabelActionResult) -> EmailLabelActionDTO:
    return EmailLabelActionDTO(
        email_id=record.email_id,
        gmail_message_id=record.gmail_message_id,
        thread_id=record.thread_id,
        added_labels=record.added_labels,
        removed_labels=record.removed_labels,
        current_labels=record.current_labels,
        archived=record.archived,
        audit_id=record.audit_id,
    )


def _to_trashed_dto(record: GmailTrashedMessageRecord) -> GmailTrashedMessageDTO:
    return GmailTrashedMessageDTO(
        gmail_message_id=record.gmail_message_id,
        thread_id=record.thread_id,
        label_ids=record.label_ids,
    )


def _to_audit_dto(record: EmailActionAuditRecord) -> EmailActionAuditDTO:
    return EmailActionAuditDTO(
        id=record.id,
        action_type=record.action_type,
        target_email_id=record.target_email_id,
        gmail_message_id=record.gmail_message_id,
        gmail_draft_id=record.gmail_draft_id,
        thread_id=record.thread_id,
        approval_id=record.approval_id,
        status=record.status,
        safe_summary=dict(record.safe_summary),
        trace_id=record.trace_id,
        created_at=record.created_at,
    )


class EmailPublicFacade:
    """Stable adapter delegating cross-feature read & Wave 2 write operations to `EmailService`."""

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

    async def get_write_capability(self, *, actor: ActorContext) -> EmailWriteCapabilityDTO:
        view = await self._service.get_connection_status(actor=actor)
        return EmailWriteCapabilityDTO(
            status=view.status,
            can_write=view.can_write,
            can_compose=view.can_compose,
            can_modify=view.can_modify,
            scopes=tuple(view.scopes),
            write_scope_notice=view.write_scope_notice,
        )

    async def get_email_for_action(
        self, *, actor: ActorContext, email_id_or_gmail_id: str
    ) -> EmailSummaryDTO:
        rec = await self._service.resolve_email_for_action(
            actor=actor, email_id_or_gmail_id=email_id_or_gmail_id
        )
        return _to_email_summary_dto(rec)

    async def create_draft(
        self,
        *,
        actor: ActorContext,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> GmailDraftDTO:
        rec = await self._service.create_draft(
            actor=actor,
            to_emails=to_emails,
            subject=subject,
            body_text=body_text,
            thread_id=thread_id,
            cc_emails=cc_emails,
            bcc_emails=bcc_emails,
        )
        return _to_draft_dto(rec)

    async def get_draft(self, *, actor: ActorContext, draft_id: str) -> GmailDraftDTO:
        return _to_draft_dto(await self._service.get_draft(actor=actor, draft_id=draft_id))

    async def preview_draft_update(
        self,
        *,
        actor: ActorContext,
        draft_id: str,
        to_emails: Sequence[str] | None = None,
        subject: str | None = None,
        body_text: str | None = None,
        thread_id: str | None = None,
        cc_emails: Sequence[str] | None = None,
        bcc_emails: Sequence[str] | None = None,
    ) -> DraftUpdatePreviewDTO:
        rec = await self._service.preview_draft_update(
            actor=actor,
            draft_id=draft_id,
            to_emails=to_emails,
            subject=subject,
            body_text=body_text,
            thread_id=thread_id,
            cc_emails=cc_emails,
            bcc_emails=bcc_emails,
        )
        return _to_draft_preview_dto(rec)

    async def apply_draft_update(
        self,
        *,
        actor: ActorContext,
        draft_id: str,
        expected_version: str,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> GmailDraftDTO:
        rec = await self._service.apply_draft_update(
            actor=actor,
            draft_id=draft_id,
            expected_version=expected_version,
            to_emails=to_emails,
            subject=subject,
            body_text=body_text,
            thread_id=thread_id,
            cc_emails=cc_emails,
            bcc_emails=bcc_emails,
        )
        return _to_draft_dto(rec)

    async def send_email_approved(
        self,
        *,
        actor: ActorContext,
        approval_id: UUID,
        idempotency_key: str,
        draft_id: str | None = None,
        expected_draft_version: str | None = None,
        to_emails: Sequence[str] = (),
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
        subject: str = "",
        body_text: str = "",
        thread_id: str | None = None,
    ) -> GmailSentMessageDTO:
        rec = await self._service.send_email_approved(
            actor=actor,
            approval_id=approval_id,
            idempotency_key=idempotency_key,
            draft_id=draft_id,
            expected_draft_version=expected_draft_version,
            to_emails=to_emails,
            cc_emails=cc_emails,
            bcc_emails=bcc_emails,
            subject=subject,
            body_text=body_text,
            thread_id=thread_id,
        )
        return _to_sent_dto(rec)

    async def label_or_archive_email(
        self,
        *,
        actor: ActorContext,
        email_id_or_gmail_id: str,
        add_labels: Sequence[str] = (),
        remove_labels: Sequence[str] = (),
        archive: bool = False,
    ) -> EmailLabelActionDTO:
        rec = await self._service.label_or_archive_email(
            actor=actor,
            email_id_or_gmail_id=email_id_or_gmail_id,
            add_labels=add_labels,
            remove_labels=remove_labels,
            archive=archive,
        )
        return _to_label_action_dto(rec)

    async def trash_email_approved(
        self,
        *,
        actor: ActorContext,
        approval_id: UUID,
        email_id_or_gmail_id: str,
    ) -> GmailTrashedMessageDTO:
        rec = await self._service.trash_email_approved(
            actor=actor,
            approval_id=approval_id,
            email_id_or_gmail_id=email_id_or_gmail_id,
        )
        return _to_trashed_dto(rec)

    async def list_action_audits(
        self, *, actor: ActorContext, limit: int = 50
    ) -> list[EmailActionAuditDTO]:
        rows = await self._service.list_action_audits(actor=actor, limit=limit)
        return [_to_audit_dto(item) for item in rows]
