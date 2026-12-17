"""Live Groq + LangSmith APAC verification script for Tickets 9-11 (Email Write & HITL)."""

from __future__ import annotations

import asyncio
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from dotenv import load_dotenv

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

load_dotenv(_REPO_ROOT / ".env")

from agent.config import AgentSettings  # noqa: E402
from agent.contracts.actor import AgentActor  # noqa: E402
from agent.contracts.tools import EmailItem, EmailThreadItem  # noqa: E402
from agent.models.embedding import OpenAICompatibleEmbeddingAdapter  # noqa: E402
from agent.models.llm import AgentLlmError, create_chat_model  # noqa: E402
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer  # noqa: E402
from agent.rag.index import InMemoryChunkStore  # noqa: E402
from agent.rag.query_engine import OmniBriefQueryEngine  # noqa: E402
from agent.rag.retriever import HybridRagRetriever  # noqa: E402
from agent.tests.test_email_wave2_tools_and_hitl import (  # noqa: E402
    _FakeEmailWritePort,
    _InMemoryApprovalPort,
)
from agent.tests.test_wave1_tools_and_crag import (  # noqa: E402
    _FakeJobsPort,
    _FakeNewsPort,
    _FakeWebSearchPort,
)
from agent.workflows.graph import AssistantRuntime, AssistantTurnResult  # noqa: E402


class _EvalEmailReadPort:
    def __init__(self, emails: list[EmailItem]) -> None:
        self._emails = emails

    async def search_emails(
        self,
        *,
        owner_id: UUID,
        query: str = "",
        limit: int = 10,
        include_spam: bool = False,
    ) -> list[EmailItem]:
        del owner_id, include_spam
        q = query.strip().lower()
        if not q:
            return self._emails[:limit]
        matched = [
            item
            for item in self._emails
            if q in item.subject.lower()
            or q in item.from_email.lower()
            or q in item.snippet.lower()
            or q in item.gmail_message_id.lower()
        ]
        return (matched or self._emails)[:limit]

    async def get_email_thread(self, *, owner_id: UUID, thread_id: str) -> EmailThreadItem | None:
        del owner_id
        thread_msgs = [item for item in self._emails if item.thread_id == thread_id]
        if not thread_msgs:
            return None
        return EmailThreadItem(
            thread_id=thread_id,
            messages=tuple(thread_msgs),
        )


async def _invoke_with_429_cooldown(
    runtime: AssistantRuntime,
    *,
    actor: AgentActor,
    session_id: str,
    user_message: str,
) -> AssistantTurnResult:
    for attempt in range(3):
        try:
            return await runtime.invoke_turn(
                actor=actor,
                session_id=session_id,
                user_message=user_message,
            )
        except AgentLlmError as exc:
            if "429" in str(exc) and attempt < 2:
                await asyncio.sleep(22.0)
                continue
            raise
    raise AssertionError("Unreachable")


async def _resume_with_429_cooldown(
    runtime: AssistantRuntime,
    *,
    actor: AgentActor,
    session_id: str,
    approval_id: str,
    decision: str,
    reason: str = "",
) -> AssistantTurnResult:
    dec: Literal["approve", "reject"] = "approve" if decision == "approve" else "reject"
    for attempt in range(3):
        try:
            return await runtime.invoke_resume_approval(
                actor=actor,
                session_id=session_id,
                approval_id=approval_id,
                decision=dec,
                reason=reason,
            )
        except AgentLlmError as exc:
            if "429" in str(exc) and attempt < 2:
                await asyncio.sleep(22.0)
                continue
            raise
    raise AssertionError("Unreachable")


async def run_verification() -> int:
    settings = AgentSettings(allow_cloud_for_email=True)
    chat_model = create_chat_model(settings)
    if not chat_model.is_configured:
        print("LLM_API_KEY is not configured in .env; skipping live Groq Wave 2 verification.")
        return 1

    actor = AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )
    canary = "PRIVATE_EMAIL_CANARY_9911"
    now = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)

    interview_email = EmailItem(
        id=uuid4(),
        gmail_message_id="eval-msg-interview-1",
        thread_id="eval-thread-interview-1",
        from_name="Talent Team",
        from_email="talent@acme.ai",
        from_domain="acme.ai",
        subject="Staff Engineer Interview Loop",
        snippet=f"Are you available Thursday 2pm UTC? Ref {canary}",
        body_clean=f"Are you available Thursday 2pm UTC? Secret ref {canary}.",
        received_at=now,
        is_read=False,
        tray="needs_reply",
        topic="career",
        urgency=5,
        is_handled=False,
    )
    promo_email = EmailItem(
        id=uuid4(),
        gmail_message_id="eval-msg-promo-2",
        thread_id="eval-thread-promo-2",
        from_name="Deals Shop",
        from_email="deals@shop.example",
        from_domain="shop.example",
        subject="Weekend Flash Sale",
        snippet="70% discount promo inside.",
        body_clean="70% discount promo inside.",
        received_at=now,
        is_read=False,
        tray="promotional",
        topic="general",
        urgency=1,
        is_handled=False,
    )

    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(settings=settings, sink=sink)
    embedder = OpenAICompatibleEmbeddingAdapter(settings=settings)
    engine = OmniBriefQueryEngine(
        retriever=HybridRagRetriever(chunk_store=InMemoryChunkStore(), embedding_port=embedder),
        tracer=tracer,
        max_top_k=settings.max_rag_top_k,
    )
    email_write_port = _FakeEmailWritePort(can_write=True)
    email_write_port.seed_email(interview_email)
    email_write_port.seed_email(promo_email)
    approval_port = _InMemoryApprovalPort()
    web_port = _FakeWebSearchPort()

    runtime = AssistantRuntime(
        settings=settings,
        chat_model=chat_model,
        query_engine=engine,
        news_port=_FakeNewsPort(uuid4()),
        email_port=_EvalEmailReadPort([interview_email, promo_email]),
        email_write_port=email_write_port,
        approval_port=approval_port,
        jobs_port=_FakeJobsPort(uuid4()),
        web_search_port=web_port,
        cv_port=None,
        tracer=tracer,
        enable_llm_subnodes=False,
    )

    # 1. Ticket 9: create_or_update_email_draft (create)
    draft_res = await _invoke_with_429_cooldown(
        runtime,
        actor=actor,
        session_id="eval-w2-draft",
        user_message=(
            "Hãy gọi tool create_or_update_email_draft để tạo Gmail draft trả lời "
            "talent@acme.ai (thread_id `eval-thread-interview-1`) với subject "
            "'Re: Staff Engineer Interview Loop' và body 'Confirming Thursday 2pm UTC "
            f"with note {canary}'."
        ),
    )
    assert "create_or_update_email_draft" in draft_res.tool_calls, (
        f"Expected create_or_update_email_draft, got {draft_res.tool_calls}"
    )
    assert len(email_write_port.drafts) == 1, f"Drafts={email_write_port.drafts}"
    created_draft = next(iter(email_write_port.drafts.values()))
    print(f"==> [Ticket 9 create_draft PASS] draft_id={created_draft.draft_id}")

    await asyncio.sleep(3.0)

    # 2. Ticket 9: create_or_update_email_draft (preview update)
    preview_res = await _invoke_with_429_cooldown(
        runtime,
        actor=actor,
        session_id="eval-w2-draft-preview",
        user_message=(
            f"Hãy gọi create_or_update_email_draft với draft_id `{created_draft.draft_id}`, "
            "apply_immediately=false để chuẩn bị preview cập nhật body thành "
            f"'Updated reply: Thursday 2pm UTC works ({canary}).' và subject "
            "'Re: Staff Engineer Interview Loop (Updated)'."
        ),
    )
    assert "create_or_update_email_draft" in preview_res.tool_calls
    assert len(preview_res.draft_previews) >= 1, (
        f"Expected draft preview in response, got {preview_res}"
    )
    print(f"==> [Ticket 9 preview_draft PASS] previews={len(preview_res.draft_previews)}")

    await asyncio.sleep(3.0)

    # 3. Ticket 10: send_email -> HITL interrupt -> approve -> execute_approved_tool
    send_session = f"eval-w2-send-{uuid4()}"
    send_interrupt = await _invoke_with_429_cooldown(
        runtime,
        actor=actor,
        session_id=send_session,
        user_message=(
            f"Hãy gọi tool send_email để gửi draft_id `{created_draft.draft_id}` tới "
            "`talent@acme.ai` với subject 'Re: Staff Engineer Interview Loop' và "
            f"body_text 'See you Thursday at 2pm UTC ({canary}).'."
        ),
    )
    assert send_interrupt.status == "awaiting_approval", f"Got {send_interrupt}"
    assert send_interrupt.pending_approval is not None
    assert len(email_write_port.sent_calls) == 0, "send_email MUST NOT send before approval!"
    send_approval_id = str(send_interrupt.pending_approval["approval_id"])
    print(f"==> [Ticket 10 send_email INTERRUPT PASS] approval_id={send_approval_id}")

    await asyncio.sleep(3.0)
    send_resumed = await _resume_with_429_cooldown(
        runtime,
        actor=actor,
        session_id=send_session,
        approval_id=send_approval_id,
        decision="approve",
        reason="Owner approved in live eval",
    )
    assert send_resumed.status == "completed", f"Got {send_resumed}"
    assert len(email_write_port.sent_calls) == 1, f"sent_calls={email_write_port.sent_calls}"
    print(f"==> [Ticket 10 send_email RESUME+EXECUTE PASS] trace={send_resumed.route_trace}")

    await asyncio.sleep(3.0)

    # 4. Ticket 11: label_or_archive_email
    label_res = await _invoke_with_429_cooldown(
        runtime,
        actor=actor,
        session_id="eval-w2-label",
        user_message=(
            "Hãy gọi tool label_or_archive_email cho email_id_or_gmail_id "
            "`eval-msg-interview-1` với add_labels=['OmniBrief/Reviewed'] và archive=true."
        ),
    )
    assert "label_or_archive_email" in label_res.tool_calls, (
        f"Expected label_or_archive_email, got {label_res.tool_calls}"
    )
    assert len(email_write_port.label_calls) == 1
    print(f"==> [Ticket 11 label_or_archive_email PASS] calls={email_write_port.label_calls}")

    await asyncio.sleep(3.0)

    # 5. Ticket 11: delete_email -> Trash-only HITL interrupt -> approve
    del_session = f"eval-w2-delete-{uuid4()}"
    del_interrupt = await _invoke_with_429_cooldown(
        runtime,
        actor=actor,
        session_id=del_session,
        user_message=(
            "Hãy gọi tool delete_email với email_id_or_gmail_id `eval-msg-promo-2` "
            "và reason 'Move promotional newsletter to Gmail Trash'."
        ),
    )
    assert del_interrupt.status == "awaiting_approval", f"Got {del_interrupt}"
    assert del_interrupt.pending_approval is not None
    assert del_interrupt.pending_approval["tool_name"] == "delete_email"
    assert del_interrupt.pending_approval["preview"].get("trash_only") is True
    assert len(email_write_port.trashed_calls) == 0, "delete_email MUST NOT trash before approval!"
    del_approval_id = str(del_interrupt.pending_approval["approval_id"])

    await asyncio.sleep(3.0)
    del_resumed = await _resume_with_429_cooldown(
        runtime,
        actor=actor,
        session_id=del_session,
        approval_id=del_approval_id,
        decision="approve",
        reason="Owner confirmed Trash move",
    )
    assert del_resumed.status == "completed", f"Got {del_resumed}"
    assert email_write_port.trashed_calls == ["eval-msg-promo-2"]
    print(
        "==> [Ticket 11 delete_email Trash-only HITL PASS] "
        f"trashed={email_write_port.trashed_calls}"
    )

    assert web_port.calls == [], "Tavily MUST remain disabled for private Gmail turns!"

    # 6. TRACE-03 Redaction check across all recorded LangSmith spans
    for ev in sink.events:
        assert canary not in repr(ev.inputs), f"Canary leaked in inputs: {ev.name}"
        assert canary not in repr(ev.outputs), f"Canary leaked in outputs: {ev.name}"
        assert canary not in repr(ev.metadata), f"Canary leaked in metadata: {ev.name}"

    expected_spans = {
        "tool.create_or_update_email_draft",
        "node.approval_gate",
        "node.execute_approved_tool",
        "tool.send_email",
        "tool.label_or_archive_email",
        "tool.delete_email",
    }
    observed_spans = {ev.name for ev in sink.events}
    missing_spans = expected_spans - observed_spans
    assert not missing_spans, f"Missing expected trace spans: {missing_spans}; got {observed_spans}"

    trace_ids = sorted({str(ev.trace_id) for ev in sink.events if ev.trace_id is not None})
    print(
        f"==> [Wave 2 ALL CHECKS + TRACE-03 PASS] total_spans={len(sink.events)} "
        f"langsmith_cloud={tracer.is_cloud_export_enabled} project={tracer.project} "
        f"trace_ids={trace_ids}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_verification()))
