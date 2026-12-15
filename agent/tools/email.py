"""Wave 1 read-only Email LangGraph tools (`search_emails`, `get_email_thread`)."""

from __future__ import annotations

import json
from datetime import UTC

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field

from agent.contracts.actor import AgentActor
from agent.contracts.rag import compute_content_hash
from agent.contracts.tools import EmailReadPort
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
            description="Search Owner's synced Emails by sender, subject, or body (excludes spam).",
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
