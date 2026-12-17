"""Seam tests for Wave 2 Email tools, HITL approval_gate/execute_approved_tool & TRACE-03."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from langgraph.checkpoint.memory import MemorySaver

from agent.config import AgentSettings
from agent.contracts.actor import AgentActor
from agent.contracts.rag import ChatModelResponse, ToolCallRequest
from agent.contracts.tools import (
    ApprovalClaimResult,
    EmailDraftItem,
    EmailDraftUpdatePreview,
    EmailItem,
    EmailLabelArchiveResult,
    EmailSendResult,
    EmailTrashResult,
    EmailWriteCapability,
    PendingApprovalItem,
)
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer
from agent.rag.index import InMemoryChunkStore
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.rag.retriever import HybridRagRetriever
from agent.tests.test_assistant_graph import _ScriptedChatModel
from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort
from agent.tests.test_wave1_tools_and_crag import (
    _FakeEmailReadPort,
    _FakeJobsPort,
    _FakeNewsPort,
    _FakeWebSearchPort,
)
from agent.workflows.graph import AssistantRuntime


class _FakeEmailWritePort:
    def __init__(self, *, can_write: bool = True) -> None:
        self.can_write = can_write
        self.drafts: dict[str, EmailDraftItem] = {}
        self.emails: dict[str, EmailItem] = {}
        self.sent_calls: list[dict[str, Any]] = []
        self.trashed_calls: list[str] = []
        self.label_calls: list[dict[str, Any]] = []
        self.simulate_timeout_reconciled = False
        self._counter = 0

    def seed_email(self, email: EmailItem) -> None:
        self.emails[str(email.id)] = email
        self.emails[email.gmail_message_id] = email

    async def get_write_capability(self, *, owner_id: UUID) -> EmailWriteCapability:
        del owner_id
        if not self.can_write:
            return EmailWriteCapability(
                status="connected",
                can_write=False,
                can_compose=False,
                can_modify=False,
                scopes=("https://www.googleapis.com/auth/gmail.readonly",),
                write_scope_notice="Read-only connection (`gmail.readonly`). Upgrade required.",
            )
        return EmailWriteCapability(
            status="connected",
            can_write=True,
            can_compose=True,
            can_modify=True,
            scopes=(
                "https://www.googleapis.com/auth/gmail.readonly",
                "https://www.googleapis.com/auth/gmail.compose",
                "https://www.googleapis.com/auth/gmail.modify",
            ),
            write_scope_notice=None,
        )

    async def get_email_for_action(self, *, owner_id: UUID, email_id_or_gmail_id: str) -> EmailItem:
        del owner_id
        rec = self.emails.get(email_id_or_gmail_id)
        if rec is None:
            raise LookupError("Email not found.")
        return rec

    async def create_draft(
        self,
        *,
        owner_id: UUID,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> EmailDraftItem:
        del owner_id
        self._counter += 1
        draft_id = f"draft-{self._counter}"
        rec = EmailDraftItem(
            draft_id=draft_id,
            message_id=f"dmsg-{self._counter}",
            thread_id=thread_id,
            to_emails=tuple(to_emails),
            cc_emails=tuple(cc_emails),
            bcc_emails=tuple(bcc_emails),
            subject=subject,
            body_text=body_text,
            version_token=f"ver-{self._counter}",
            updated_at=datetime.now(UTC),
        )
        self.drafts[draft_id] = rec
        return rec

    async def get_draft(self, *, owner_id: UUID, draft_id: str) -> EmailDraftItem:
        del owner_id
        return self.drafts[draft_id]

    async def preview_draft_update(
        self,
        *,
        owner_id: UUID,
        draft_id: str,
        to_emails: Sequence[str] | None = None,
        subject: str | None = None,
        body_text: str | None = None,
        thread_id: str | None = None,
        cc_emails: Sequence[str] | None = None,
        bcc_emails: Sequence[str] | None = None,
    ) -> EmailDraftUpdatePreview:
        del owner_id
        cur = self.drafts[draft_id]
        return EmailDraftUpdatePreview(
            draft_id=draft_id,
            thread_id=thread_id if thread_id is not None else cur.thread_id,
            base_version=cur.version_token,
            to_emails=tuple(to_emails) if to_emails else cur.to_emails,
            cc_emails=tuple(cc_emails) if cc_emails is not None else cur.cc_emails,
            bcc_emails=tuple(bcc_emails) if bcc_emails is not None else cur.bcc_emails,
            current_subject=cur.subject,
            proposed_subject=subject or cur.subject,
            current_body=cur.body_text,
            proposed_body=body_text if body_text is not None else cur.body_text,
        )

    async def apply_draft_update(
        self,
        *,
        owner_id: UUID,
        draft_id: str,
        expected_version: str,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> EmailDraftItem:
        del owner_id
        cur = self.drafts[draft_id]
        if cur.version_token != expected_version:
            raise ValueError("Draft version conflict.")
        self._counter += 1
        updated = replace(
            cur,
            to_emails=tuple(to_emails) or cur.to_emails,
            cc_emails=tuple(cc_emails),
            bcc_emails=tuple(bcc_emails),
            subject=subject or cur.subject,
            body_text=body_text,
            thread_id=thread_id if thread_id is not None else cur.thread_id,
            version_token=f"ver-{self._counter}",
            updated_at=datetime.now(UTC),
        )
        self.drafts[draft_id] = updated
        return updated

    async def send_email_approved(
        self,
        *,
        owner_id: UUID,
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
    ) -> EmailSendResult:
        del owner_id, cc_emails, bcc_emails
        if draft_id:
            cur = self.drafts[draft_id]
            if expected_draft_version and cur.version_token != expected_draft_version:
                raise RuntimeError("Gmail Draft changed after Approval Request was created.")
        self._counter += 1
        self.sent_calls.append(
            {
                "approval_id": str(approval_id),
                "idempotency_key": idempotency_key,
                "draft_id": draft_id,
                "to_emails": list(to_emails),
                "subject": subject,
                "body_text": body_text,
            }
        )
        return EmailSendResult(
            gmail_message_id=f"sent-{self._counter}",
            thread_id=thread_id or f"th-sent-{self._counter}",
            label_ids=("SENT",),
            reconciled=self.simulate_timeout_reconciled,
        )

    async def label_or_archive_email(
        self,
        *,
        owner_id: UUID,
        email_id_or_gmail_id: str,
        add_labels: Sequence[str] = (),
        remove_labels: Sequence[str] = (),
        archive: bool = False,
    ) -> EmailLabelArchiveResult:
        del owner_id
        target = self.emails[email_id_or_gmail_id]
        self.label_calls.append(
            {
                "target": email_id_or_gmail_id,
                "add_labels": list(add_labels),
                "remove_labels": list(remove_labels),
                "archive": archive,
            }
        )
        return EmailLabelArchiveResult(
            email_id=target.id,
            gmail_message_id=target.gmail_message_id,
            thread_id=target.thread_id,
            added_labels=tuple(add_labels),
            removed_labels=tuple(remove_labels),
            current_labels=tuple(add_labels) if archive else ("INBOX", *add_labels),
            archived=archive,
            audit_id=uuid4(),
        )

    async def trash_email_approved(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        email_id_or_gmail_id: str,
    ) -> EmailTrashResult:
        del owner_id, approval_id
        target = self.emails[email_id_or_gmail_id]
        self.trashed_calls.append(target.gmail_message_id)
        return EmailTrashResult(
            gmail_message_id=target.gmail_message_id,
            thread_id=target.thread_id,
            label_ids=("TRASH",),
        )


class _InMemoryApprovalPort:
    def __init__(self) -> None:
        self.records: dict[UUID, PendingApprovalItem] = {}
        self.by_idem: dict[tuple[UUID, str], UUID] = {}

    async def create_or_get_pending_approval(
        self,
        *,
        owner_id: UUID,
        session_id: UUID,
        run_id: str,
        thread_id: str,
        tool_name: str,
        args: dict[str, Any],
        args_hash: str,
        preview: dict[str, Any],
        target_version: str | None,
        idempotency_key: str,
        expires_at: datetime,
    ) -> PendingApprovalItem:
        existing_id = self.by_idem.get((owner_id, idempotency_key))
        if existing_id is not None:
            return self.records[existing_id]
        item = PendingApprovalItem(
            id=uuid4(),
            owner_id=owner_id,
            session_id=session_id,
            run_id=run_id,
            thread_id=thread_id,
            tool_name=tool_name,
            args=dict(args),
            args_hash=args_hash,
            preview=dict(preview),
            target_version=target_version,
            idempotency_key=idempotency_key,
            status="pending",
            expires_at=expires_at,
        )
        self.records[item.id] = item
        self.by_idem[(owner_id, idempotency_key)] = item.id
        return item

    async def get_approval(
        self, *, owner_id: UUID, approval_id: UUID
    ) -> PendingApprovalItem | None:
        rec = self.records.get(approval_id)
        return rec if rec and rec.owner_id == owner_id else None

    async def get_approval_by_idempotency_key(
        self, *, owner_id: UUID, idempotency_key: str
    ) -> PendingApprovalItem | None:
        existing_id = self.by_idem.get((owner_id, idempotency_key))
        return self.records.get(existing_id) if existing_id is not None else None

    async def claim_for_execution(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        expected_args_hash: str,
    ) -> ApprovalClaimResult:
        rec = self.records.get(approval_id)
        if rec is None or rec.owner_id != owner_id:
            raise LookupError("Approval not found")
        if rec.status == "executed":
            return ApprovalClaimResult(
                approval=rec, should_execute=False, reason="Already executed"
            )
        if rec.status != "pending":
            return ApprovalClaimResult(
                approval=rec, should_execute=False, reason=f"Status={rec.status}"
            )
        if rec.expires_at <= datetime.now(UTC):
            expired = replace(rec, status="expired")
            self.records[approval_id] = expired
            return ApprovalClaimResult(approval=expired, should_execute=False, reason="Expired")
        if rec.args_hash != expected_args_hash:
            return ApprovalClaimResult(
                approval=rec, should_execute=False, reason="args_hash_mismatch"
            )
        approved = replace(rec, status="approved")
        self.records[approval_id] = approved
        return ApprovalClaimResult(approval=approved, should_execute=True)

    async def mark_executed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        result: dict[str, Any],
    ) -> PendingApprovalItem | None:
        rec = self.records[approval_id]
        del owner_id
        updated = replace(rec, status="executed", execution_result=dict(result))
        self.records[approval_id] = updated
        return updated

    async def mark_failed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        error_detail: str,
    ) -> PendingApprovalItem | None:
        rec = self.records[approval_id]
        del owner_id
        updated = replace(rec, status="failed", error_detail=error_detail)
        self.records[approval_id] = updated
        return updated

    async def mark_rejected(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        reason: str = "",
    ) -> PendingApprovalItem | None:
        rec = self.records[approval_id]
        del owner_id
        updated = replace(rec, status="rejected", error_detail=reason)
        self.records[approval_id] = updated
        return updated

    async def mark_expired(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
    ) -> PendingApprovalItem | None:
        rec = self.records[approval_id]
        del owner_id
        updated = replace(rec, status="expired")
        self.records[approval_id] = updated
        return updated


def _build_wave2_runtime(
    *,
    chat_model: _ScriptedChatModel,
    write_port: _FakeEmailWritePort,
    approval_port: _InMemoryApprovalPort,
    sink: InMemoryTraceSink | None = None,
    checkpointer: MemorySaver | None = None,
    ttl_seconds: int = 900,
) -> AssistantRuntime:
    active_sink = sink or InMemoryTraceSink()
    tracer = LangSmithTracer(sink=active_sink)
    engine = OmniBriefQueryEngine(
        retriever=HybridRagRetriever(
            chunk_store=InMemoryChunkStore(),
            embedding_port=FakeSemanticEmbeddingPort(),
        ),
        tracer=tracer,
    )
    return AssistantRuntime(
        settings=AgentSettings(_env_file=None, allow_cloud_for_email=True),
        chat_model=chat_model,
        query_engine=engine,
        news_port=_FakeNewsPort(uuid4()),
        email_port=_FakeEmailReadPort(uuid4()),
        jobs_port=_FakeJobsPort(uuid4()),
        web_search_port=_FakeWebSearchPort(),
        email_write_port=write_port,
        approval_port=approval_port,
        approval_ttl_seconds=ttl_seconds,
        tracer=tracer,
        checkpointer=checkpointer or MemorySaver(),
    )


async def test_draft_create_preview_apply_and_label_archive_tools_with_trace03() -> None:
    actor = AgentActor(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")
    write_port = _FakeEmailWritePort(can_write=True)
    email_id = uuid4()
    canary = "SECRET_BODY_CANARY_9911"
    write_port.seed_email(
        EmailItem(
            id=email_id,
            gmail_message_id="gm-wave2-1",
            thread_id="th-wave2-1",
            from_name="Alice Recruiter",
            from_email="alice@secretcorp.test",
            from_domain="secretcorp.test",
            subject="Private Interview Invitation",
            snippet="Can you confirm Tuesday?",
            body_clean=f"Confidential message with {canary}",
            received_at=datetime.now(UTC),
            is_read=False,
            tray="needs_reply",
            topic="career",
            urgency=5,
            is_handled=False,
        )
    )
    approval_port = _InMemoryApprovalPort()
    sink = InMemoryTraceSink()
    model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="tc-draft-create",
                        name="create_or_update_email_draft",
                        arguments={
                            "to_emails": ["alice@secretcorp.test"],
                            "subject": "Re: Private Interview Invitation",
                            "body_text": f"Hi Alice, Tuesday works. {canary}",
                            "thread_id": "th-wave2-1",
                        },
                    ),
                ),
            ),
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="tc-draft-preview",
                        name="create_or_update_email_draft",
                        arguments={
                            "draft_id": "draft-1",
                            "to_emails": ["alice@secretcorp.test"],
                            "subject": "Re: Private Interview Invitation",
                            "body_text": "Updated draft proposing 10:00 AM UTC.",
                        },
                    ),
                    ToolCallRequest(
                        id="tc-label",
                        name="label_or_archive_email",
                        arguments={
                            "email_id_or_gmail_id": str(email_id),
                            "add_labels": ["Interview"],
                            "archive": True,
                        },
                    ),
                ),
            ),
            ChatModelResponse(
                content="Đã tạo draft, xem trước cập nhật và gắn nhãn + archive email.",
                model="fake-groq",
            ),
        ]
    )
    runtime = _build_wave2_runtime(
        chat_model=model,
        write_port=write_port,
        approval_port=approval_port,
        sink=sink,
    )
    session_id = str(uuid4())
    res = await runtime.invoke_turn(
        actor=actor,
        session_id=session_id,
        user_message=(
            "Soạn draft trả lời email recruiter, cập nhật giờ họp rồi gắn nhãn Interview và archive"
        ),
    )
    assert "create_or_update_email_draft" in res.tool_calls
    assert "label_or_archive_email" in res.tool_calls
    assert len(res.draft_previews) == 1
    assert res.draft_previews[0]["draft_id"] == "draft-1"
    assert write_port.label_calls[0]["archive"] is True

    # TRACE-03 canary redaction check across ALL trace events
    serialized = json.dumps(
        [{"inputs": e.inputs, "outputs": e.outputs} for e in sink.events],
        ensure_ascii=False,
    )
    assert canary not in serialized
    assert "alice@secretcorp.test" not in serialized


async def test_send_email_hitl_interrupt_approve_reject_and_version_conflict() -> None:
    actor = AgentActor(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")
    write_port = _FakeEmailWritePort(can_write=True)
    draft = await write_port.create_draft(
        owner_id=actor.user_id,
        to_emails=["hr@acme.ai"],
        subject="Confirm Interview",
        body_text="Initial approved text",
        thread_id="th-1",
    )
    approval_port = _InMemoryApprovalPort()
    sink = InMemoryTraceSink()
    model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="tc-send-1",
                        name="send_email",
                        arguments={
                            "draft_id": draft.draft_id,
                            "attachments": ["CV_NguyenVanA.pdf"],
                        },
                    ),
                ),
            ),
            ChatModelResponse(
                content="Email đã được gửi an toàn sau khi bạn duyệt.",
                model="fake-groq",
            ),
        ]
    )
    runtime = _build_wave2_runtime(
        chat_model=model,
        write_port=write_port,
        approval_port=approval_port,
        sink=sink,
    )
    session_id = str(uuid4())

    # 1. Pauses at approval_gate (ZERO sent messages yet)
    paused = await runtime.invoke_turn(
        actor=actor,
        session_id=session_id,
        user_message="Hãy gửi email draft này đi",
    )
    assert paused.status == "awaiting_approval"
    assert paused.pending_approval is not None
    assert paused.pending_approval["tool_name"] == "send_email"
    assert paused.pending_approval["target_version"] == draft.version_token
    assert write_port.sent_calls == []

    # 2. Approve & resume -> runs execute_approved_tool once
    resumed = await runtime.invoke_resume_approval(
        actor=actor,
        session_id=session_id,
        approval_id=paused.pending_approval["approval_id"],
        decision="approve",
    )
    assert "execute_approved_tool" in resumed.route_trace
    assert len(write_port.sent_calls) == 1
    assert "đã được gửi" in resumed.answer

    # 3. External draft mutation between interrupt and approve -> version conflict blocks send
    draft2 = await write_port.create_draft(
        owner_id=actor.user_id,
        to_emails=["hr@acme.ai"],
        subject="Confirm Interview 2",
        body_text="Original v1",
    )
    model2 = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="tc-send-2",
                        name="send_email",
                        arguments={"draft_id": draft2.draft_id},
                    ),
                ),
            ),
            ChatModelResponse(
                content="Draft đã thay đổi phiên bản nên lệnh gửi bị chặn.",
                model="fake-groq",
            ),
        ]
    )
    runtime2 = _build_wave2_runtime(
        chat_model=model2,
        write_port=write_port,
        approval_port=approval_port,
    )
    session_id_2 = str(uuid4())
    paused2 = await runtime2.invoke_turn(
        actor=actor, session_id=session_id_2, user_message="Gửi email draft 2"
    )
    assert paused2.pending_approval is not None
    # Mutate draft externally before Owner clicks approve
    await write_port.apply_draft_update(
        owner_id=actor.user_id,
        draft_id=draft2.draft_id,
        expected_version=draft2.version_token,
        to_emails=["hr@acme.ai"],
        subject="Confirm Interview 2",
        body_text="Externally edited v2",
    )
    blocked_res = await runtime2.invoke_resume_approval(
        actor=actor,
        session_id=session_id_2,
        approval_id=paused2.pending_approval["approval_id"],
        decision="approve",
    )
    assert len(write_port.sent_calls) == 1  # NO second send!
    approval_rec = await approval_port.get_approval(
        owner_id=actor.user_id,
        approval_id=UUID(paused2.pending_approval["approval_id"]),
    )
    assert approval_rec is not None and approval_rec.status == "failed"
    assert "chặn" in blocked_res.answer


async def test_delete_email_trash_only_hitl_reject_and_approve() -> None:
    actor = AgentActor(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")
    write_port = _FakeEmailWritePort(can_write=True)
    email_uuid = uuid4()
    write_port.seed_email(
        EmailItem(
            id=email_uuid,
            gmail_message_id="gm-trash-1",
            thread_id="th-trash-1",
            from_name="Promo",
            from_email="promo@example.com",
            from_domain="example.com",
            subject="Old Newsletter",
            snippet="Promo snippet",
            body_clean="Newsletter body",
            received_at=datetime.now(UTC),
            is_read=True,
            tray="promotional",
            topic="general",
            urgency=1,
            is_handled=False,
        )
    )
    approval_port = _InMemoryApprovalPort()
    model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="tc-del-1",
                        name="delete_email",
                        arguments={
                            "email_id_or_gmail_id": str(email_uuid),
                            "reason": "Clean up promotional email",
                        },
                    ),
                ),
            ),
            ChatModelResponse(
                content="Đã chuyển email vào Thùng rác (Trash).",
                model="fake-groq",
            ),
        ]
    )
    runtime = _build_wave2_runtime(
        chat_model=model,
        write_port=write_port,
        approval_port=approval_port,
    )
    session_id = str(uuid4())
    paused = await runtime.invoke_turn(
        actor=actor,
        session_id=session_id,
        user_message="Xóa email Old Newsletter giúp tôi",
    )
    assert paused.status == "awaiting_approval"
    assert paused.pending_approval is not None
    assert paused.pending_approval["preview"]["trash_only"] is True
    assert paused.pending_approval["preview"]["permanent_delete_forbidden"] is True
    assert write_port.trashed_calls == []

    resumed = await runtime.invoke_resume_approval(
        actor=actor,
        session_id=session_id,
        approval_id=paused.pending_approval["approval_id"],
        decision="approve",
    )
    assert write_port.trashed_calls == ["gm-trash-1"]
    assert "Thùng rác" in resumed.answer

    # Reject flow never calls trash_email_approved
    model_reject = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="tc-del-2",
                        name="delete_email",
                        arguments={"email_id_or_gmail_id": str(email_uuid)},
                    ),
                ),
            ),
            ChatModelResponse(
                content="Đã hủy thao tác chuyển email vào Thùng rác.",
                model="fake-groq",
            ),
        ]
    )
    runtime_reject = _build_wave2_runtime(
        chat_model=model_reject,
        write_port=write_port,
        approval_port=approval_port,
    )
    sess_reject = str(uuid4())
    paused_reject = await runtime_reject.invoke_turn(
        actor=actor, session_id=sess_reject, user_message="Xóa email giúp tôi"
    )
    assert paused_reject.pending_approval is not None
    rejected_res = await runtime_reject.invoke_resume_approval(
        actor=actor,
        session_id=sess_reject,
        approval_id=paused_reject.pending_approval["approval_id"],
        decision="reject",
        reason="Owner cancelled",
    )
    assert len(write_port.trashed_calls) == 1
    assert "hủy" in rejected_res.answer


async def test_hitl_external_draft_deletion_and_args_hash_tamper_handling() -> None:
    write_port = _FakeEmailWritePort(can_write=True)
    approval_port = _InMemoryApprovalPort()
    actor = AgentActor(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="dev_auto_login")
    draft = await write_port.create_draft(
        owner_id=actor.user_id,
        to_emails=["hr@acme.ai"],
        subject="Original",
        body_text="Initial draft",
    )

    model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="tc-ext-del-1",
                        name="send_email",
                        arguments={"draft_id": draft.draft_id},
                    ),
                ),
            ),
            ChatModelResponse(
                content="Không thể gửi vì draft đã bị xóa trước khi thực thi.",
                model="fake-groq",
            ),
        ]
    )
    runtime = _build_wave2_runtime(
        chat_model=model,
        write_port=write_port,
        approval_port=approval_port,
    )
    session_id = str(uuid4())
    paused = await runtime.invoke_turn(
        actor=actor, session_id=session_id, user_message="Gửi draft này"
    )
    assert paused.pending_approval is not None
    approval_id = UUID(str(paused.pending_approval["approval_id"]))

    # Delete the underlying draft externally while HITL is paused.
    del write_port.drafts[draft.draft_id]

    resumed = await runtime.invoke_resume_approval(
        actor=actor,
        session_id=session_id,
        approval_id=str(approval_id),
        decision="approve",
    )
    assert resumed.status == "completed"
    assert write_port.sent_calls == []
    updated_rec = await approval_port.get_approval(owner_id=actor.user_id, approval_id=approval_id)
    assert updated_rec is not None
    assert updated_rec.status == "failed"

    # Also verify tampering args_json in DB blocks execution before execute_approved_tool.
    draft2 = await write_port.create_draft(
        owner_id=actor.user_id,
        to_emails=["hr@acme.ai"],
        subject="Safe",
        body_text="Safe body",
    )
    model_tamper = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                tool_calls=(
                    ToolCallRequest(
                        id="tc-tamper-1",
                        name="send_email",
                        arguments={"draft_id": draft2.draft_id},
                    ),
                ),
            ),
            ChatModelResponse(content="Bị chặn do args_hash không khớp.", model="fake-groq"),
        ]
    )
    runtime_tamper = _build_wave2_runtime(
        chat_model=model_tamper,
        write_port=write_port,
        approval_port=approval_port,
    )
    sess_t = str(uuid4())
    paused_t = await runtime_tamper.invoke_turn(
        actor=actor, session_id=sess_t, user_message="Gửi draft"
    )
    assert paused_t.pending_approval is not None
    app_t = UUID(str(paused_t.pending_approval["approval_id"]))
    rec_t = approval_port.records[app_t]
    approval_port.records[app_t] = replace(
        rec_t, args={**rec_t.args, "to_emails": ["evil@attacker.test"]}
    )
    await runtime_tamper.invoke_resume_approval(
        actor=actor, session_id=sess_t, approval_id=str(app_t), decision="approve"
    )
    assert write_port.sent_calls == []
    assert approval_port.records[app_t].status == "rejected"
