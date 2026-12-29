"""Wave 1 read-only Email LangGraph tools (`search_emails`, `get_email_thread`)."""

from __future__ import annotations

import json
import re
from datetime import UTC

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agent.contracts.actor import AgentActor
from agent.contracts.rag import compute_content_hash
from agent.contracts.tools import EmailReadPort, EmailWritePort
from agent.observability.tracing import LangSmithTracer
from agent.tools.common import (
    check_actor_valid,
    error_tool_json,
    to_evidence_dict,
    unauthorized_tool_json,
)


class SearchEmailsInput(BaseModel):
    """Input schema for searching synced Emails (excluding spam by default)."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        default="",
        max_length=300,
        description="Search text across sender, subject, or clean body.",
    )
    limit: int = Field(default=5, ge=1, le=20, description="Max Emails to return.")
    include_spam: bool = Field(
        default=False,
        description="Whether to include Emails in the `spam` Tray (defaults to False).",
    )


class GetEmailThreadInput(BaseModel):
    """Input schema for loading a chronological Gmail conversation thread."""

    model_config = ConfigDict(extra="forbid")

    thread_id: str = Field(min_length=1, max_length=128, description="Gmail thread ID.")


def build_email_read_tools(
    *,
    email_port: EmailReadPort,
    actor: AgentActor,
    tracer: LangSmithTracer | None = None,
) -> list[StructuredTool]:
    """Build actor-bound read-only Email tools with strict `TRACE-03` redaction."""
    active_tracer = tracer or LangSmithTracer()

    async def _search_emails(
        query: str = "",
        limit: int = 5,
        include_spam: bool = False,
    ) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        async with active_tracer.trace_span(
            name="tool.search_emails",
            run_type="tool",
            inputs={
                "tool_name": "search_emails",
                "domain": "email",
                "query": query,
                "limit": limit,
            },
            domain_hint="email",
        ) as span:
            try:
                items = await email_port.search_emails(
                    owner_id=actor.user_id,
                    query=query.strip(),
                    limit=max(1, min(limit, 20)),
                    include_spam=include_spam,
                )
            except Exception as exc:
                span.set_error(type(exc).__name__)
                return error_tool_json("Failed to search synced Emails.")

            payload = {
                "status": "ok" if items else "empty",
                "emails": [
                    {
                        "id": str(item.id),
                        "gmail_message_id": item.gmail_message_id,
                        "thread_id": item.thread_id,
                        "from_name": item.from_name,
                        "from_email": item.from_email,
                        "subject": item.subject,
                        "snippet": item.snippet,
                        "body_clean": item.body_clean[:2000],
                        "received_at": item.received_at.astimezone(UTC).isoformat(),
                        "tray": item.tray,
                        "topic": item.topic,
                        "urgency": item.urgency,
                        "is_handled": item.is_handled,
                    }
                    for item in items
                ],
                "evidence": [
                    to_evidence_dict(
                        domain="email",
                        source_id=str(item.id),
                        title=item.subject or f"Email from {item.from_email}",
                        locator=f"thread:{item.thread_id}",
                        content_hash=compute_content_hash(f"{item.subject}\n\n{item.body_clean}"),
                        canonical_url=f"https://mail.google.com/mail/u/0/#inbox/{item.thread_id}",
                        score=min(1.0, (item.urgency or 3) / 5.0),
                        excerpt=(item.body_clean or item.snippet)[:500],
                        published_at=item.received_at.astimezone(UTC).isoformat(),
                    )
                    for item in items
                ],
            }
            span.set_outputs({"status": payload["status"], "hit_count": len(items)})
            return json.dumps(payload, ensure_ascii=False)

    async def _get_email_thread(thread_id: str) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        async with active_tracer.trace_span(
            name="tool.get_email_thread",
            run_type="tool",
            inputs={"tool_name": "get_email_thread", "domain": "email", "thread_id": thread_id},
            domain_hint="email",
        ) as span:
            try:
                thread = await email_port.get_email_thread(
                    owner_id=actor.user_id, thread_id=thread_id.strip()
                )
            except Exception as exc:
                span.set_error(type(exc).__name__)
                return error_tool_json("Failed to load Email thread.")

            if thread is None or not thread.messages:
                span.set_outputs({"status": "empty"})
                return json.dumps({"status": "empty", "thread": None, "evidence": []})

            payload = {
                "status": "ok",
                "thread": {
                    "thread_id": thread.thread_id,
                    "messages": [
                        {
                            "id": str(msg.id),
                            "from_name": msg.from_name,
                            "from_email": msg.from_email,
                            "subject": msg.subject,
                            "body_clean": msg.body_clean[:3000],
                            "received_at": msg.received_at.astimezone(UTC).isoformat(),
                            "tray": msg.tray,
                            "topic": msg.topic,
                        }
                        for msg in thread.messages
                    ],
                },
                "evidence": [
                    to_evidence_dict(
                        domain="email",
                        source_id=str(msg.id),
                        title=msg.subject or f"Email from {msg.from_email}",
                        locator=f"thread:{thread.thread_id}",
                        content_hash=compute_content_hash(f"{msg.subject}\n\n{msg.body_clean}"),
                        canonical_url=f"https://mail.google.com/mail/u/0/#inbox/{thread.thread_id}",
                        score=min(1.0, (msg.urgency or 3) / 5.0),
                        excerpt=(msg.body_clean or msg.snippet)[:500],
                        published_at=msg.received_at.astimezone(UTC).isoformat(),
                    )
                    for msg in thread.messages
                ],
            }
            span.set_outputs({"status": "ok", "hit_count": len(thread.messages)})
            return json.dumps(payload, ensure_ascii=False)

    return [
        StructuredTool.from_function(
            coroutine=_search_emails,
            name="search_emails",
            description=(
                "Search Owner's synced Emails by sender, subject, clean body, or recent inbox "
                "metadata (excludes spam) and obtain `thread_id`/`gmail_message_id`. "
                "Automatically chain `get_email_thread` for full chronological context, or use "
                "`rag_search_knowledge(domains=['email'])` for deep semantic lookups."
            ),
            args_schema=SearchEmailsInput,
            metadata={"risk_level": "read"},
        ),
        StructuredTool.from_function(
            coroutine=_get_email_thread,
            name="get_email_thread",
            description="Read all chronological Emails inside a Gmail conversation thread.",
            args_schema=GetEmailThreadInput,
            metadata={"risk_level": "read"},
        ),
    ]


# ----------------------------------------------------------------------
# Wave 2 Email Write & HITL Tools (Tickets 9, 10, 11)
# ----------------------------------------------------------------------


_SAFE_GMAIL_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _validate_tool_header_str(value: str, *, field_name: str) -> str:
    if "\r" in value or "\n" in value:
        raise ValueError(f"{field_name} must not contain CR or LF characters.")
    return value


def _validate_tool_recipients(emails: list[str] | None, *, field_name: str) -> list[str] | None:
    if emails is None:
        return None
    for raw in emails:
        item = raw.strip()
        if not item:
            continue
        _validate_tool_header_str(item, field_name=field_name)
        if "@" not in item or any(ch.isspace() for ch in item) or len(item) > 254:
            raise ValueError(f"Invalid email address in {field_name}.")
    return emails


def _validate_tool_gmail_id(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if ".." in cleaned or not _SAFE_GMAIL_ID_RE.match(cleaned):
        raise ValueError(f"Invalid {field_name} format.")
    return cleaned


class CreateOrUpdateEmailDraftInput(BaseModel):
    """Input schema for creating a Gmail Draft or previewing/applying a draft update."""

    model_config = ConfigDict(extra="forbid")

    to_emails: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Recipient email addresses (required when creating a new draft).",
    )
    cc_emails: list[str] | None = Field(default=None, max_length=20, description="CC recipients.")
    bcc_emails: list[str] | None = Field(default=None, max_length=20, description="BCC recipients.")
    subject: str = Field(default="", max_length=300, description="Email subject line.")
    body_text: str = Field(
        min_length=1,
        max_length=20000,
        description="Plain-text Email draft body.",
    )
    thread_id: str | None = Field(
        default=None,
        max_length=128,
        description="Optional Gmail thread ID so the draft replies in the right thread.",
    )
    draft_id: str | None = Field(
        default=None,
        max_length=128,
        description="Existing Gmail Draft ID when preparing or applying an update.",
    )
    expected_version: str | None = Field(
        default=None,
        max_length=64,
        description="Draft version token when applying an already-previewed edit.",
    )
    apply_immediately: bool = Field(
        default=False,
        description=(
            "False (default) returns an Owner-reviewable draft preview diff when updating "
            "`draft_id`; True applies immediately only when `expected_version` is supplied."
        ),
    )

    @field_validator("to_emails", "cc_emails", "bcc_emails")
    @classmethod
    def _check_draft_recipients(cls, value: list[str] | None, info: object) -> list[str] | None:
        return _validate_tool_recipients(value, field_name=str(getattr(info, "field_name", "to")))

    @field_validator("subject")
    @classmethod
    def _check_draft_subject(cls, value: str) -> str:
        return _validate_tool_header_str(value, field_name="subject")

    @field_validator("thread_id", "draft_id")
    @classmethod
    def _check_draft_ids(cls, value: str | None, info: object) -> str | None:
        return _validate_tool_gmail_id(value, field_name=str(getattr(info, "field_name", "id")))

    @model_validator(mode="after")
    def _validate_target(self) -> CreateOrUpdateEmailDraftInput:
        if not self.draft_id:
            if not self.to_emails:
                raise ValueError("`to_emails` is required when creating a new Gmail Draft.")
            if not self.subject.strip():
                raise ValueError("`subject` is required when creating a new Gmail Draft.")
        if self.apply_immediately and self.draft_id and not self.expected_version:
            raise ValueError("`expected_version` is required when applying a draft update.")
        return self


class LabelOrArchiveEmailInput(BaseModel):
    """Input schema for reversible Gmail label / archive operations (separate from local Tray)."""

    model_config = ConfigDict(extra="forbid")

    email_id_or_gmail_id: str = Field(
        min_length=1,
        max_length=128,
        description="OmniBrief Email UUID or Gmail message ID.",
    )
    add_labels: list[str] = Field(
        default_factory=list, max_length=10, description="Gmail label names/IDs to add."
    )
    remove_labels: list[str] = Field(
        default_factory=list, max_length=10, description="Gmail label names/IDs to remove."
    )
    archive: bool = Field(
        default=False,
        description="If True, removes the Gmail INBOX label (archives in Gmail only).",
    )

    @model_validator(mode="after")
    def _validate_mutation(self) -> LabelOrArchiveEmailInput:
        if not self.add_labels and not self.remove_labels and not self.archive:
            raise ValueError("Provide at least one label change or set `archive=True`.")
        return self


class SendEmailInput(BaseModel):
    """Input schema for high-impact `send_email` (always gated by Owner Approval Request)."""

    model_config = ConfigDict(extra="forbid")

    draft_id: str | None = Field(
        default=None,
        max_length=128,
        description="Existing Gmail Draft ID to send, if sending an approved draft.",
    )
    to_emails: list[str] = Field(
        default_factory=list,
        max_length=20,
        description="Recipient email addresses (required when `draft_id` is omitted).",
    )
    cc_emails: list[str] = Field(default_factory=list, max_length=20, description="CC recipients.")
    bcc_emails: list[str] = Field(
        default_factory=list, max_length=20, description="BCC recipients."
    )
    subject: str = Field(default="", max_length=300, description="Email subject.")
    body_text: str = Field(default="", max_length=20000, description="Plain-text body.")
    thread_id: str | None = Field(default=None, max_length=128, description="Gmail thread ID.")
    attachments: list[str] = Field(
        default_factory=list,
        max_length=10,
        description="Optional descriptive attachment names displayed in Approval Request.",
    )

    @field_validator("to_emails", "cc_emails", "bcc_emails")
    @classmethod
    def _check_send_recipients(cls, value: list[str], info: object) -> list[str]:
        res = _validate_tool_recipients(value, field_name=str(getattr(info, "field_name", "to")))
        return res or []

    @field_validator("subject")
    @classmethod
    def _check_send_subject(cls, value: str) -> str:
        return _validate_tool_header_str(value, field_name="subject")

    @field_validator("thread_id", "draft_id")
    @classmethod
    def _check_send_ids(cls, value: str | None, info: object) -> str | None:
        return _validate_tool_gmail_id(value, field_name=str(getattr(info, "field_name", "id")))

    @model_validator(mode="after")
    def _validate_send_target(self) -> SendEmailInput:
        if not self.draft_id:
            if not self.to_emails or not self.subject.strip():
                raise ValueError("Provide either `draft_id` OR both `to_emails` and `subject`.")
        return self


class DeleteEmailInput(BaseModel):
    """Input schema for high-impact `delete_email` (moves to Gmail Trash ONLY; purge forbidden)."""

    model_config = ConfigDict(extra="forbid")

    email_id_or_gmail_id: str = Field(
        min_length=1,
        max_length=128,
        description="OmniBrief Email UUID or Gmail message ID to move into Gmail Trash.",
    )
    reason: str = Field(
        default="",
        max_length=300,
        description="Short reason shown on the Owner Approval Request card.",
    )


def _insufficient_scope_payload(action: str, notice: str | None) -> str:
    return json.dumps(
        {
            "status": "insufficient_scope",
            "action": action,
            "required_scopes": ["gmail.compose", "gmail.modify"],
            "message": notice
            or (
                "Kết nối Gmail hiện tại chỉ có quyền đọc (`gmail.readonly`). "
                "Vui lòng nâng cấp quyền OAuth Gmail để dùng chức năng này."
            ),
            "evidence": [],
        },
        ensure_ascii=False,
    )


def build_email_write_tools(
    *,
    email_write_port: EmailWritePort,
    actor: AgentActor,
    tracer: LangSmithTracer | None = None,
) -> list[StructuredTool]:
    """Build actor-bound Wave 2 Gmail write & HITL-gated tools with `TRACE-03` redaction."""
    active_tracer = tracer or LangSmithTracer()

    async def _create_or_update_email_draft(
        body_text: str,
        to_emails: list[str] | None = None,
        cc_emails: list[str] | None = None,
        bcc_emails: list[str] | None = None,
        subject: str = "",
        thread_id: str | None = None,
        draft_id: str | None = None,
        expected_version: str | None = None,
        apply_immediately: bool = False,
    ) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        to_list = [item.strip() for item in (to_emails or []) if item.strip()]
        cc_list = [item.strip() for item in (cc_emails or []) if item.strip()]
        bcc_list = [item.strip() for item in (bcc_emails or []) if item.strip()]

        async with active_tracer.trace_span(
            name="tool.create_or_update_email_draft",
            run_type="tool",
            inputs={
                "tool_name": "create_or_update_email_draft",
                "domain": "email",
                "draft_id": draft_id,
                "thread_id": thread_id,
                "to_emails": to_list,
                "subject": subject,
                "body_text": body_text,
            },
            domain_hint="email",
        ) as span:
            cap = await email_write_port.get_write_capability(owner_id=actor.user_id)
            if not cap.can_compose:
                span.set_outputs({"status": "insufficient_scope", "can_compose": False})
                return _insufficient_scope_payload(
                    "create_or_update_email_draft", cap.write_scope_notice
                )

            try:
                if draft_id and not apply_immediately:
                    preview = await email_write_port.preview_draft_update(
                        owner_id=actor.user_id,
                        draft_id=draft_id,
                        to_emails=to_list or None,
                        subject=subject or None,
                        body_text=body_text,
                        thread_id=thread_id,
                        cc_emails=cc_list if cc_emails is not None else None,
                        bcc_emails=bcc_list if bcc_emails is not None else None,
                    )
                    payload = {
                        "status": "ok",
                        "mode": "preview_update",
                        "draft_preview": {
                            "draft_id": preview.draft_id,
                            "thread_id": preview.thread_id,
                            "base_version": preview.base_version,
                            "to_emails": list(preview.to_emails),
                            "cc_emails": list(preview.cc_emails),
                            "bcc_emails": list(preview.bcc_emails),
                            "current_subject": preview.current_subject,
                            "proposed_subject": preview.proposed_subject,
                            "current_body": preview.current_body,
                            "proposed_body": preview.proposed_body,
                        },
                        "message": (
                            f"Đã chuẩn bị bản xem trước cập nhật Draft `{preview.draft_id}` "
                            f"(phiên bản `{preview.base_version}`). "
                            "Hãy nhấn nút Áp dụng để ghi đè cùng draft."
                        ),
                        "evidence": [
                            to_evidence_dict(
                                domain="email",
                                source_id=preview.draft_id,
                                title=f"Draft Preview: {preview.proposed_subject}",
                                locator=f"draft:{preview.draft_id}",
                                content_hash=compute_content_hash(preview.proposed_body),
                                canonical_url=(
                                    f"https://mail.google.com/mail/u/0/#drafts/{preview.draft_id}"
                                ),
                                score=0.95,
                                excerpt=preview.proposed_body[:400],
                            )
                        ],
                    }
                    span.set_outputs(
                        {
                            "status": "ok",
                            "mode": "preview_update",
                            "draft_id": preview.draft_id,
                            "base_version": preview.base_version,
                        }
                    )
                    return json.dumps(payload, ensure_ascii=False)

                if draft_id and apply_immediately:
                    updated = await email_write_port.apply_draft_update(
                        owner_id=actor.user_id,
                        draft_id=draft_id,
                        expected_version=expected_version or "",
                        to_emails=to_list,
                        subject=subject,
                        body_text=body_text,
                        thread_id=thread_id,
                        cc_emails=cc_list,
                        bcc_emails=bcc_list,
                    )
                    payload = {
                        "status": "ok",
                        "mode": "updated",
                        "draft": {
                            "draft_id": updated.draft_id,
                            "message_id": updated.message_id,
                            "thread_id": updated.thread_id,
                            "to_emails": list(updated.to_emails),
                            "subject": updated.subject,
                            "version_token": updated.version_token,
                        },
                        "evidence": [
                            to_evidence_dict(
                                domain="email",
                                source_id=updated.draft_id,
                                title=f"Gmail Draft: {updated.subject}",
                                locator=f"draft:{updated.draft_id}",
                                content_hash=compute_content_hash(updated.body_text),
                                canonical_url=(
                                    f"https://mail.google.com/mail/u/0/#drafts/{updated.draft_id}"
                                ),
                                score=0.98,
                                excerpt=updated.body_text[:400],
                                published_at=updated.updated_at.astimezone(UTC).isoformat(),
                            )
                        ],
                    }
                    span.set_outputs(
                        {
                            "status": "ok",
                            "mode": "updated",
                            "draft_id": updated.draft_id,
                            "draft_version": updated.version_token,
                        }
                    )
                    return json.dumps(payload, ensure_ascii=False)

                created = await email_write_port.create_draft(
                    owner_id=actor.user_id,
                    to_emails=to_list,
                    subject=subject,
                    body_text=body_text,
                    thread_id=thread_id,
                    cc_emails=cc_list,
                    bcc_emails=bcc_list,
                )
                payload = {
                    "status": "ok",
                    "mode": "created",
                    "draft": {
                        "draft_id": created.draft_id,
                        "message_id": created.message_id,
                        "thread_id": created.thread_id,
                        "to_emails": list(created.to_emails),
                        "subject": created.subject,
                        "version_token": created.version_token,
                    },
                    "evidence": [
                        to_evidence_dict(
                            domain="email",
                            source_id=created.draft_id,
                            title=f"Gmail Draft: {created.subject}",
                            locator=f"draft:{created.draft_id}",
                            content_hash=compute_content_hash(created.body_text),
                            canonical_url=(
                                f"https://mail.google.com/mail/u/0/#drafts/{created.draft_id}"
                            ),
                            score=0.98,
                            excerpt=created.body_text[:400],
                            published_at=created.updated_at.astimezone(UTC).isoformat(),
                        )
                    ],
                }
                span.set_outputs(
                    {
                        "status": "ok",
                        "mode": "created",
                        "draft_id": created.draft_id,
                        "draft_version": created.version_token,
                    }
                )
                return json.dumps(payload, ensure_ascii=False)
            except Exception as exc:
                span.set_error(type(exc).__name__)
                raw_detail = getattr(exc, "detail", None)
                detail = (
                    raw_detail
                    if isinstance(raw_detail, str) and raw_detail.strip()
                    else "Draft operation failed."
                )
                return error_tool_json(detail)

    async def _label_or_archive_email(
        email_id_or_gmail_id: str,
        add_labels: list[str] | None = None,
        remove_labels: list[str] | None = None,
        archive: bool = False,
    ) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        adds = [item.strip() for item in (add_labels or []) if item.strip()]
        removes = [item.strip() for item in (remove_labels or []) if item.strip()]
        async with active_tracer.trace_span(
            name="tool.label_or_archive_email",
            run_type="tool",
            inputs={
                "tool_name": "label_or_archive_email",
                "domain": "email",
                "gmail_message_id": email_id_or_gmail_id,
                "added_labels": adds,
                "removed_labels": removes,
                "archived": archive,
            },
            domain_hint="email",
        ) as span:
            cap = await email_write_port.get_write_capability(owner_id=actor.user_id)
            if not cap.can_modify:
                span.set_outputs({"status": "insufficient_scope", "can_modify": False})
                return _insufficient_scope_payload("label_or_archive_email", cap.write_scope_notice)
            try:
                res = await email_write_port.label_or_archive_email(
                    owner_id=actor.user_id,
                    email_id_or_gmail_id=email_id_or_gmail_id,
                    add_labels=adds,
                    remove_labels=removes,
                    archive=archive,
                )
            except Exception as exc:
                span.set_error(type(exc).__name__)
                detail = getattr(exc, "detail", None) or "Failed to label/archive Email in Gmail."
                return error_tool_json(str(detail))

            payload = {
                "status": "ok",
                "action_type": "label_or_archive",
                "gmail_message_id": res.gmail_message_id,
                "thread_id": res.thread_id,
                "added_labels": list(res.added_labels),
                "removed_labels": list(res.removed_labels),
                "current_labels": list(res.current_labels),
                "archived": res.archived,
                "audit_id": str(res.audit_id),
                "local_tray_unchanged": True,
                "evidence": [
                    to_evidence_dict(
                        domain="email",
                        source_id=str(res.email_id or res.gmail_message_id),
                        title=f"Gmail Label/Archive ({res.gmail_message_id})",
                        locator=f"gmail:{res.gmail_message_id}",
                        content_hash=compute_content_hash(
                            f"{res.gmail_message_id}:{','.join(res.current_labels)}"
                        ),
                        canonical_url=(
                            "https://mail.google.com/mail/u/0/#inbox/"
                            f"{res.thread_id or res.gmail_message_id}"
                        ),
                        score=0.95,
                        excerpt=(
                            f"Gmail labels reconciled: {', '.join(res.current_labels)}; "
                            f"archived={res.archived}; audit_id={res.audit_id}"
                        ),
                    )
                ],
            }
            span.set_outputs(
                {
                    "status": "ok",
                    "gmail_message_id": res.gmail_message_id,
                    "archived": res.archived,
                    "audit_id": str(res.audit_id),
                }
            )
            return json.dumps(payload, ensure_ascii=False)

    async def _send_email_gate_only(**kwargs: object) -> str:
        # Defense in depth (SAFE-02): send_email goes via approval_gate + execute_approved_tool
        del kwargs
        return error_tool_json("`send_email` requires Owner Approval Request confirmation.")

    async def _delete_email_gate_only(**kwargs: object) -> str:
        # Defense in depth (SAFE-02): delete_email goes via approval_gate + execute_approved_tool
        del kwargs
        return error_tool_json(
            "`delete_email` (Trash only) requires Owner Approval Request confirmation."
        )

    return [
        StructuredTool.from_function(
            coroutine=_create_or_update_email_draft,
            name="create_or_update_email_draft",
            description=(
                "Create a new Gmail Draft in a thread, or build a version-checked preview diff "
                "before updating an existing Gmail Draft."
            ),
            args_schema=CreateOrUpdateEmailDraftInput,
            metadata={"risk_level": "reversible_write"},
        ),
        StructuredTool.from_function(
            coroutine=_label_or_archive_email,
            name="label_or_archive_email",
            description=(
                "Apply or remove Gmail labels and/or archive an Email in Gmail (removes INBOX; "
                "does not alter local OmniBrief Tray or Handled state)."
            ),
            args_schema=LabelOrArchiveEmailInput,
            metadata={"risk_level": "reversible_write"},
        ),
        StructuredTool.from_function(
            coroutine=_send_email_gate_only,
            name="send_email",
            description=(
                "High-impact tool: Propose sending a Gmail Draft or Email. Call this tool "
                "immediately when requested so the runtime approval_gate creates an Owner "
                "Approval Request card before any message is sent."
            ),
            args_schema=SendEmailInput,
            metadata={"risk_level": "high_impact"},
        ),
        StructuredTool.from_function(
            coroutine=_delete_email_gate_only,
            name="delete_email",
            description=(
                "High-impact tool: Propose moving an Email to Gmail Trash (30-day recovery; "
                "permanent deletion forbidden). Call this tool immediately when requested so "
                "the runtime approval_gate creates an Owner Approval Request card."
            ),
            args_schema=DeleteEmailInput,
            metadata={"risk_level": "high_impact"},
        ),
    ]
