"""Deep HITL `ApprovalCoordinator` owning Email Approval Request invariants (`ADR-0008`/`0010`)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from agent.contracts.actor import AgentActor
from agent.contracts.rag import compute_content_hash
from agent.contracts.tools import ApprovalPort, EmailWritePort, PendingApprovalItem
from agent.observability.tracing import LangSmithTracer
from agent.prompts.assistant import wrap_untrusted_tool_output
from agent.tools.common import to_evidence_dict
from agent.tools.email import DeleteEmailInput, SendEmailInput


def canonical_json_hash(payload: Mapping[str, Any]) -> str:
    """Compute a deterministic SHA-256 hash over canonical JSON payload."""
    encoded = json.dumps(
        dict(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _wrap_tool_message(
    *, call_id: str, tool_name: str, payload: Mapping[str, Any]
) -> dict[str, Any]:
    raw_json = json.dumps(dict(payload), ensure_ascii=False)
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "name": tool_name,
        "content": wrap_untrusted_tool_output(tool_name=tool_name, payload_json=raw_json),
    }


@dataclass(frozen=True)
class ApprovalPrepareResult:
    """Result of preparing an Approval Request prior to LangGraph `interrupt()`."""

    call_id: str
    approval: PendingApprovalItem | None = None
    interrupt_payload: dict[str, Any] | None = None
    rejection_tool_message: dict[str, Any] | None = None


@dataclass(frozen=True)
class ApprovalDecisionResult:
    """Validated Owner decision outcome returned after resuming from `interrupt()`."""

    approved: bool
    decision_map: dict[str, Any]
    approval_record: dict[str, Any] | None = None
    cancel_tool_message: dict[str, Any] | None = None


@dataclass(frozen=True)
class ApprovalExecutionResult:
    """Result of claiming and executing an approved high-impact Email action."""

    tool_message: dict[str, Any] | None
    new_evidence: list[dict[str, Any]]


class ApprovalCoordinator:
    """Coordinates validation, scope checks, preview locking, and idempotent execution."""

    def __init__(
        self,
        *,
        email_write_port: EmailWritePort | None,
        approval_port: ApprovalPort | None,
        tracer: LangSmithTracer,
        approval_ttl_seconds: int = 900,
    ) -> None:
        self._email_write_port = email_write_port
        self._approval_port = approval_port
        self._tracer = tracer
        self._approval_ttl_seconds = max(30, approval_ttl_seconds)

    async def prepare_request(
        self,
        *,
        actor: AgentActor,
        call: Mapping[str, Any],
        session_id: str,
        message_count: int,
        step_count: int,
    ) -> ApprovalPrepareResult:
        """Validate args/scope and persist an idempotent Approval Request before `interrupt()`."""
        call_id = str(call.get("id") or "call_approval")
        tool_name = str(call.get("name") or "")
        raw_args = dict(call.get("arguments") or {})
        try:
            session_uuid = UUID(session_id)
        except ValueError:
            session_uuid = actor.user_id

        async with self._tracer.trace_span(
            name="node.approval_gate",
            run_type="chain",
            inputs={"tool_name": tool_name},
            domain_hint="email",
        ) as span:
            if self._email_write_port is None or self._approval_port is None:
                span.set_outputs({"route_next": "agent", "status": "unavailable"})
                return ApprovalPrepareResult(
                    call_id=call_id,
                    rejection_tool_message=_wrap_tool_message(
                        call_id=call_id,
                        tool_name=tool_name,
                        payload={
                            "status": "error",
                            "error_message": (
                                "Approval Gate or Gmail Write Port is not configured."
                            ),
                        },
                    ),
                )

            try:
                if tool_name == "send_email":
                    normalized_args: dict[str, Any] = SendEmailInput(**raw_args).model_dump(
                        mode="json"
                    )
                    required_scope_attr = "can_compose"
                elif tool_name == "delete_email":
                    normalized_args = DeleteEmailInput(**raw_args).model_dump(mode="json")
                    required_scope_attr = "can_modify"
                else:
                    raise ValueError(f"Unsupported high-impact tool `{tool_name}`.")
            except (ValidationError, ValueError) as exc:
                span.set_outputs({"route_next": "agent", "status": "invalid_args"})
                return ApprovalPrepareResult(
                    call_id=call_id,
                    rejection_tool_message=_wrap_tool_message(
                        call_id=call_id,
                        tool_name=tool_name,
                        payload={"status": "error", "error_message": str(exc)},
                    ),
                )

            cap = await self._email_write_port.get_write_capability(owner_id=actor.user_id)
            if not getattr(cap, required_scope_attr, False):
                span.set_outputs({"route_next": "agent", "status": "insufficient_scope"})
                return ApprovalPrepareResult(
                    call_id=call_id,
                    rejection_tool_message=_wrap_tool_message(
                        call_id=call_id,
                        tool_name=tool_name,
                        payload={
                            "status": "insufficient_scope",
                            "tool_name": tool_name,
                            "required_scopes": ["gmail.compose", "gmail.modify"],
                            "message": cap.write_scope_notice
                            or (
                                "Kết nối Gmail hiện tại chỉ có quyền đọc (`gmail.readonly`). "
                                "Vui lòng nâng cấp quyền OAuth Gmail trước khi thực hiện."
                            ),
                        },
                    ),
                )

            # Reuse existing row on replay after Command(resume=...) so external changes
            # while paused do not abort before interrupt().
            raw_idem = f"{actor.user_id}:{session_uuid}:{message_count}:{step_count}:{call_id}"
            idem_key = hashlib.sha256(raw_idem.encode()).hexdigest()
            approval = await self._approval_port.get_approval_by_idempotency_key(
                owner_id=actor.user_id,
                idempotency_key=idem_key,
            )
            if approval is None:
                try:
                    preview, target_version = await self._build_preview_and_lock_target(
                        actor=actor,
                        tool_name=tool_name,
                        normalized_args=normalized_args,
                    )
                except Exception as exc:
                    raw_detail = getattr(exc, "detail", None)
                    err_detail = (
                        raw_detail
                        if isinstance(raw_detail, str) and raw_detail.strip()
                        else "Requested target could not be loaded."
                    )
                    span.set_outputs({"route_next": "agent", "status": "target_error"})
                    return ApprovalPrepareResult(
                        call_id=call_id,
                        rejection_tool_message=_wrap_tool_message(
                            call_id=call_id,
                            tool_name=tool_name,
                            payload={"status": "error", "error_message": err_detail},
                        ),
                    )

                args_hash = canonical_json_hash(
                    {
                        "tool_name": tool_name,
                        "args": normalized_args,
                        "target_version": target_version,
                    }
                )
                expires_at = datetime.now(UTC) + timedelta(seconds=self._approval_ttl_seconds)
                approval = await self._approval_port.create_or_get_pending_approval(
                    owner_id=actor.user_id,
                    session_id=session_uuid,
                    run_id=f"{session_id}:{call_id}",
                    thread_id=session_id,
                    tool_name=tool_name,
                    args=normalized_args,
                    args_hash=args_hash,
                    preview=preview,
                    target_version=target_version,
                    idempotency_key=idem_key,
                    expires_at=expires_at,
                )

            interrupt_payload = {
                "approval_id": str(approval.id),
                "session_id": str(approval.session_id),
                "tool_name": approval.tool_name,
                "status": approval.status,
                "args_hash": approval.args_hash,
                "target_version": approval.target_version,
                "preview": dict(approval.preview),
                "expires_at": approval.expires_at.astimezone(UTC).isoformat(),
            }
            span.set_outputs(
                {
                    "approval_id": str(approval.id),
                    "approval_status": approval.status,
                    "args_hash": approval.args_hash[:12],
                }
            )
            return ApprovalPrepareResult(
                call_id=call_id,
                approval=approval,
                interrupt_payload=interrupt_payload,
            )

    async def _build_preview_and_lock_target(
        self,
        *,
        actor: AgentActor,
        tool_name: str,
        normalized_args: dict[str, Any],
    ) -> tuple[dict[str, Any], str | None]:
        assert self._email_write_port is not None
        if tool_name == "send_email":
            draft_id_arg = normalized_args.get("draft_id")
            if isinstance(draft_id_arg, str) and draft_id_arg.strip():
                live_draft = await self._email_write_port.get_draft(
                    owner_id=actor.user_id, draft_id=draft_id_arg.strip()
                )
                normalized_args["to_emails"] = list(live_draft.to_emails)
                normalized_args["cc_emails"] = list(live_draft.cc_emails)
                normalized_args["bcc_emails"] = list(live_draft.bcc_emails)
                normalized_args["subject"] = live_draft.subject
                normalized_args["body_text"] = live_draft.body_text
                normalized_args["thread_id"] = live_draft.thread_id
                return (
                    {
                        "action_label": "Send Gmail Draft",
                        "draft_id": live_draft.draft_id,
                        "draft_version": live_draft.version_token,
                        "thread_id": live_draft.thread_id,
                        "to_emails": list(live_draft.to_emails),
                        "cc_emails": list(live_draft.cc_emails),
                        "bcc_emails": list(live_draft.bcc_emails),
                        "subject": live_draft.subject,
                        "body_preview": live_draft.body_text[:1500],
                        "attachments": list(normalized_args.get("attachments") or []),
                    },
                    live_draft.version_token,
                )
            return (
                {
                    "action_label": "Send Email",
                    "draft_id": None,
                    "draft_version": None,
                    "thread_id": normalized_args.get("thread_id"),
                    "to_emails": list(normalized_args.get("to_emails") or []),
                    "cc_emails": list(normalized_args.get("cc_emails") or []),
                    "bcc_emails": list(normalized_args.get("bcc_emails") or []),
                    "subject": str(normalized_args.get("subject") or ""),
                    "body_preview": str(normalized_args.get("body_text") or "")[:1500],
                    "attachments": list(normalized_args.get("attachments") or []),
                },
                None,
            )

        target_id = str(normalized_args.get("email_id_or_gmail_id") or "")
        target_email = await self._email_write_port.get_email_for_action(
            owner_id=actor.user_id,
            email_id_or_gmail_id=target_id,
        )
        normalized_args["email_id_or_gmail_id"] = str(target_email.id)
        return (
            {
                "action_label": "Move Email to Gmail Trash (30-day recovery)",
                "email_id": str(target_email.id),
                "gmail_message_id": target_email.gmail_message_id,
                "thread_id": target_email.thread_id,
                "from_name": target_email.from_name,
                "from_email": target_email.from_email,
                "subject": target_email.subject,
                "received_at": target_email.received_at.astimezone(UTC).isoformat(),
                "reason": str(normalized_args.get("reason") or ""),
                "trash_only": True,
                "permanent_delete_forbidden": True,
            },
            target_email.gmail_message_id,
        )

    async def evaluate_decision(
        self,
        *,
        actor: AgentActor,
        approval: PendingApprovalItem,
        call_id: str,
        decision_raw: Any,
    ) -> ApprovalDecisionResult:
        """Verify approval ID and payload hash integrity after resuming from `interrupt()`."""
        decision_map = (
            dict(decision_raw)
            if isinstance(decision_raw, Mapping)
            else {"action": str(decision_raw)}
        )
        action = str(decision_map.get("action", "reject")).strip().lower()
        dec_approval_id = decision_map.get("approval_id")
        approval_id_matches = dec_approval_id is None or str(dec_approval_id) == str(approval.id)
        verified_hash = canonical_json_hash(
            {
                "tool_name": approval.tool_name,
                "args": dict(approval.args),
                "target_version": approval.target_version,
            }
        )
        hash_intact = verified_hash == approval.args_hash
        if action == "approve" and approval_id_matches and hash_intact:
            return ApprovalDecisionResult(
                approved=True,
                decision_map=decision_map,
                approval_record={
                    "approval_id": str(approval.id),
                    "tool_call_id": call_id,
                    "tool_name": approval.tool_name,
                    "args": dict(approval.args),
                    "args_hash": verified_hash,
                    "target_version": approval.target_version,
                    "idempotency_key": approval.idempotency_key,
                },
            )

        if not hash_intact:
            reason = "Approval Request payload hash integrity check failed."
        elif not approval_id_matches:
            reason = "Approval decision ID mismatch."
        else:
            reason = str(decision_map.get("reason") or "Owner declined or approval expired.")

        if approval.status == "pending" and self._approval_port is not None:
            await self._approval_port.mark_rejected(
                owner_id=actor.user_id,
                approval_id=approval.id,
                reason=reason,
            )

        return ApprovalDecisionResult(
            approved=False,
            decision_map=decision_map,
            cancel_tool_message=_wrap_tool_message(
                call_id=call_id,
                tool_name=approval.tool_name,
                payload={
                    "status": "rejected",
                    "approval_id": str(approval.id),
                    "tool_name": approval.tool_name,
                    "message": reason,
                },
            ),
        )

    async def execute_approved(
        self,
        *,
        actor: AgentActor,
        approval_record: Mapping[str, Any],
    ) -> ApprovalExecutionResult:
        """Atomically claim and execute a verified approved Email action once."""
        call_id = str(approval_record.get("tool_call_id") or "call_approved")
        tool_name = str(approval_record.get("tool_name") or "")
        args = dict(approval_record.get("args") or {})
        args_hash = str(approval_record.get("args_hash") or "")
        target_version = (
            str(approval_record["target_version"])
            if isinstance(approval_record.get("target_version"), str)
            else None
        )
        idempotency_key = str(approval_record.get("idempotency_key") or "")
        approval_uuid = UUID(str(approval_record.get("approval_id")))
        new_evidence: list[dict[str, Any]] = []

        async with self._tracer.trace_span(
            name="node.execute_approved_tool",
            run_type="chain",
            inputs={
                "approval_id": str(approval_uuid),
                "tool_name": tool_name,
                "args_hash": args_hash[:12],
            },
            domain_hint="email",
        ) as span:
            if self._email_write_port is None or self._approval_port is None:
                return ApprovalExecutionResult(tool_message=None, new_evidence=[])

            recomputed_hash = canonical_json_hash(
                {
                    "tool_name": tool_name,
                    "args": args,
                    "target_version": target_version,
                }
            )
            claim = await self._approval_port.claim_for_execution(
                owner_id=actor.user_id,
                approval_id=approval_uuid,
                expected_args_hash=recomputed_hash,
            )
            if not claim.should_execute:
                if claim.approval.status == "executed" and claim.approval.execution_result:
                    replay_payload = {
                        **dict(claim.approval.execution_result),
                        "idempotent_replay": True,
                    }
                    span.set_outputs({"status": "executed", "idempotent_replay": True})
                    return ApprovalExecutionResult(
                        tool_message=_wrap_tool_message(
                            call_id=call_id,
                            tool_name=tool_name,
                            payload=replay_payload,
                        ),
                        new_evidence=[],
                    )
                span.set_outputs({"status": "blocked", "approval_status": claim.approval.status})
                return ApprovalExecutionResult(
                    tool_message=_wrap_tool_message(
                        call_id=call_id,
                        tool_name=tool_name,
                        payload={
                            "status": claim.approval.status,
                            "approval_id": str(approval_uuid),
                            "error_message": claim.reason
                            or f"Approval Request cannot execute ({claim.approval.status}).",
                        },
                    ),
                    new_evidence=[],
                )

            async with self._tracer.trace_span(
                name=f"tool.{tool_name}",
                run_type="tool",
                inputs={
                    "tool_name": tool_name,
                    "domain": "email",
                    "approval_id": str(approval_uuid),
                    "draft_id": args.get("draft_id"),
                },
                domain_hint="email",
            ) as tool_span:
                try:
                    exec_result, ev_item = await self._invoke_email_action(
                        actor=actor,
                        approval_uuid=approval_uuid,
                        tool_name=tool_name,
                        args=args,
                        target_version=target_version,
                        idempotency_key=idempotency_key,
                        tool_span=tool_span,
                    )
                    new_evidence.append(ev_item)
                    await self._approval_port.mark_executed(
                        owner_id=actor.user_id,
                        approval_id=approval_uuid,
                        result=exec_result,
                    )
                    span.set_outputs({"status": "executed", "approval_id": str(approval_uuid)})
                    return ApprovalExecutionResult(
                        tool_message=_wrap_tool_message(
                            call_id=call_id,
                            tool_name=tool_name,
                            payload=exec_result,
                        ),
                        new_evidence=new_evidence,
                    )
                except Exception as exc:
                    raw_detail = getattr(exc, "detail", None)
                    detail = (
                        raw_detail
                        if isinstance(raw_detail, str) and raw_detail.strip()
                        else "Approved Email action failed during execution."
                    )
                    await self._approval_port.mark_failed(
                        owner_id=actor.user_id,
                        approval_id=approval_uuid,
                        error_detail=detail,
                    )
                    tool_span.set_error(type(exc).__name__)
                    span.set_error(type(exc).__name__)
                    return ApprovalExecutionResult(
                        tool_message=_wrap_tool_message(
                            call_id=call_id,
                            tool_name=tool_name,
                            payload={
                                "status": "failed",
                                "approval_id": str(approval_uuid),
                                "error_message": detail,
                            },
                        ),
                        new_evidence=[],
                    )

    async def _invoke_email_action(
        self,
        *,
        actor: AgentActor,
        approval_uuid: UUID,
        tool_name: str,
        args: dict[str, Any],
        target_version: str | None,
        idempotency_key: str,
        tool_span: Any,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        assert self._email_write_port is not None
        if tool_name == "send_email":
            sent = await self._email_write_port.send_email_approved(
                owner_id=actor.user_id,
                approval_id=approval_uuid,
                idempotency_key=idempotency_key,
                draft_id=(
                    str(args["draft_id"])
                    if isinstance(args.get("draft_id"), str) and args["draft_id"]
                    else None
                ),
                expected_draft_version=target_version,
                to_emails=list(args.get("to_emails") or []),
                cc_emails=list(args.get("cc_emails") or []),
                bcc_emails=list(args.get("bcc_emails") or []),
                subject=str(args.get("subject") or ""),
                body_text=str(args.get("body_text") or ""),
                thread_id=(
                    str(args["thread_id"])
                    if isinstance(args.get("thread_id"), str) and args["thread_id"]
                    else None
                ),
            )
            ev_item = to_evidence_dict(
                domain="email",
                source_id=sent.gmail_message_id,
                title=f"Sent Email ({sent.gmail_message_id})",
                locator=f"thread:{sent.thread_id}",
                content_hash=compute_content_hash(f"sent:{sent.gmail_message_id}:{sent.thread_id}"),
                canonical_url=f"https://mail.google.com/mail/u/0/#sent/{sent.thread_id}",
                score=1.0,
                excerpt=(
                    f"Email sent successfully (gmail_message_id={sent.gmail_message_id}, "
                    f"reconciled={sent.reconciled})."
                ),
            )
            tool_span.set_outputs(
                {
                    "status": "ok",
                    "gmail_message_id": sent.gmail_message_id,
                    "reconciled": sent.reconciled,
                }
            )
            return (
                {
                    "status": "ok",
                    "action_type": "send_email",
                    "approval_id": str(approval_uuid),
                    "gmail_message_id": sent.gmail_message_id,
                    "thread_id": sent.thread_id,
                    "reconciled": sent.reconciled,
                    "evidence": [ev_item],
                },
                ev_item,
            )

        if tool_name == "delete_email":
            trashed = await self._email_write_port.trash_email_approved(
                owner_id=actor.user_id,
                approval_id=approval_uuid,
                email_id_or_gmail_id=str(args.get("email_id_or_gmail_id") or ""),
            )
            ev_item = to_evidence_dict(
                domain="email",
                source_id=trashed.gmail_message_id,
                title=f"Moved to Gmail Trash ({trashed.gmail_message_id})",
                locator=f"trash:{trashed.gmail_message_id}",
                content_hash=compute_content_hash(
                    f"trash:{trashed.gmail_message_id}:{','.join(trashed.label_ids)}"
                ),
                canonical_url="https://mail.google.com/mail/u/0/#trash",
                score=1.0,
                excerpt=(
                    f"Moved to Gmail Trash (trash_only=True, labels={list(trashed.label_ids)})."
                ),
            )
            tool_span.set_outputs(
                {
                    "status": "ok",
                    "gmail_message_id": trashed.gmail_message_id,
                    "trashed": True,
                    "trash_only": True,
                }
            )
            return (
                {
                    "status": "ok",
                    "action_type": "trash_email",
                    "approval_id": str(approval_uuid),
                    "gmail_message_id": trashed.gmail_message_id,
                    "thread_id": trashed.thread_id,
                    "trashed": True,
                    "trash_only": True,
                    "evidence": [ev_item],
                },
                ev_item,
            )

        raise ValueError(f"Unsupported approved tool `{tool_name}`.")
