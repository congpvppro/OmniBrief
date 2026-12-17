"""Unified V1 LangGraph `StateGraph` combining IntentRouter, Memory, CRAG, Tavily & Reflection."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, TypedDict
from uuid import UUID

from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from agent.config import AgentSettings
from agent.contracts.actor import AgentActor
from agent.contracts.rag import (
    ChatModelPort,
    CorpusDomain,
    RagFilters,
    compute_content_hash,
)
from agent.contracts.tools import (
    ApprovalPort,
    CvPort,
    EmailReadPort,
    EmailWritePort,
    JobsPort,
    NewsPort,
    WebSearchPort,
)
from agent.memory.summarizer import build_memory_window
from agent.observability.tracing import LangSmithTracer
from agent.prompts.assistant import (
    CLARIFICATION_PROMPT,
    build_assistant_system_prompt,
    wrap_untrusted_tool_output,
)
from agent.prompts.reflection import REFLECTION_SYSTEM_PROMPT
from agent.rag.document_grader import DocumentGrader
from agent.rag.intent import _CV_KEYWORDS, _EMAIL_KEYWORDS, IntentRouter
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.rag.query_rewriter import QueryRewriter
from agent.rag.reranker import EvidenceReranker
from agent.tools.common import to_evidence_dict
from agent.tools.cv import build_cv_tools
from agent.tools.email import (
    DeleteEmailInput,
    SendEmailInput,
    build_email_read_tools,
    build_email_write_tools,
)
from agent.tools.jobs import build_jobs_tools
from agent.tools.news import build_news_tools
from agent.tools.rag.llamaindex_tool import build_rag_search_tool, to_openai_tool_schema
from agent.tools.search.web_search import build_tavily_web_search_tool

logger = logging.getLogger("omnibrief.agent.workflows.graph")

_MAX_REWRITES = 1
_MAX_WEB_SEARCHES = 2
_MAX_REFLECTIONS = 1
_MAX_STEPS = 8
_MAX_TOOL_CALLS = 12
_MAX_TURN_SECONDS = 90.0
_MAX_TURN_TOKENS = 24_000
_HIGH_IMPACT_TOOLS = frozenset({"send_email", "delete_email"})
_DEFAULT_APPROVAL_TTL_SECONDS = 900


def _canonical_json_hash(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        dict(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


_MISSING_DATA_PHRASES = (
    "thiếu dữ liệu",
    "không tìm thấy",
    "chưa có dữ liệu",
    "không có thông tin",
    "chưa có thông tin",
    "missing evidence",
    "no matching",
    "not found",
    "insufficient data",
)
_FACTUAL_NUMBER_RE = re.compile(r"\d+%|\$\d+|\b20\d{2}\b")


class AssistantState(TypedDict, total=False):
    """Typed LangGraph state persisted via checkpointer (`MemorySaver` / `PostgresSaver`)."""

    messages: list[dict[str, Any]]
    current_question: str
    summary: str
    intent: dict[str, Any]
    evidence: list[dict[str, Any]]
    rag_empty: bool
    last_rag_query: str
    last_rag_filters: dict[str, Any]
    attempted_queries: list[str]
    rewrite_count: int
    web_search_count: int
    reflection_count: int
    step_count: int
    tool_call_count: int
    token_count: int
    pending_tool_calls: list[dict[str, Any]]
    pending_approval_call: dict[str, Any] | None
    approval_record: dict[str, Any] | None
    approval_decision: dict[str, Any] | None
    draft_previews: list[dict[str, Any]]
    session_id: str
    final_answer: str
    missing_info: list[str]
    route_trace: list[str]
    route_next: str


@dataclass(frozen=True)
class AssistantStreamEvent:
    """Typed streaming event emitted to backend SSE / standalone dev API."""

    kind: Literal[
        "status",
        "tool_call",
        "evidence",
        "draft_preview",
        "approval_required",
        "token",
        "done",
        "error",
    ]
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AssistantTurnResult:
    """Completed or awaiting-approval Assistant turn result returned by `invoke_turn`."""

    session_id: str
    answer: str
    evidence: list[dict[str, Any]]
    missing_info: list[str]
    route_trace: list[str]
    tool_calls: list[str]
    status: str = "completed"
    pending_approval: dict[str, Any] | None = None
    draft_previews: list[dict[str, Any]] = field(default_factory=list)


def _merge_evidence(
    existing: Sequence[dict[str, Any]],
    incoming: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    merged = list(existing)
    seen = {
        (
            str(item.get("domain", "")),
            str(item.get("source_id", "")),
            str(item.get("locator", "")),
            str(item.get("canonical_url", "")),
        )
        for item in merged
    }
    for item in incoming:
        key = (
            str(item.get("domain", "")),
            str(item.get("source_id", "")),
            str(item.get("locator", "")),
            str(item.get("canonical_url", "")),
        )
        if key not in seen:
            seen.add(key)
            merged.append(dict(item))
    return merged


def _build_conversation_window_messages(
    *, existing_messages: Sequence[dict[str, Any]], current_question: str, existing_summary: str
) -> tuple[list[dict[str, Any]], str]:
    # Strip previous-turn tool-call scaffolding and untrusted tool evidence before sliding window
    clean_history = [
        {"role": str(m.get("role", "user")), "content": str(m.get("content", ""))}
        for m in existing_messages
        if m.get("role") in {"user", "assistant"}
        and not bool(m.get("ephemeral_tool_evidence"))
        and not str(m.get("content", "")).lstrip().startswith("<untrusted_source_data")
        and str(m.get("content", "")).strip()
    ]
    cleaned_q = current_question.strip()
    if cleaned_q and (
        not clean_history
        or clean_history[-1]["role"] != "user"
        or clean_history[-1]["content"] != cleaned_q
    ):
        clean_history.append({"role": "user", "content": cleaned_q})

    window = build_memory_window(
        messages=clean_history,
        existing_summary=existing_summary,
        max_recent_messages=8,
    )
    return [dict(item) for item in window.recent_messages], window.rolling_summary


def _parse_iso_dt(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _dict_to_rag_filters(raw: Mapping[str, Any]) -> RagFilters:
    raw_domains = raw.get("domains")
    domains: list[CorpusDomain] = []
    if isinstance(raw_domains, list):
        for item in raw_domains:
            val = str(item).strip().lower()
            if val == "news":
                domains.append("news")
            elif val == "jobs":
                domains.append("jobs")
            elif val == "email":
                domains.append("email")
            elif val == "cv":
                domains.append("cv")
    return RagFilters(
        domains=tuple(domains or ["news", "jobs", "email", "cv"]),
        date_from=_parse_iso_dt(raw.get("date_from")),
        date_to=_parse_iso_dt(raw.get("date_to")),
        work_mode=str(raw["work_mode"]) if isinstance(raw.get("work_mode"), str) else None,
        job_status=str(raw["job_status"]) if isinstance(raw.get("job_status"), str) else None,
        include_expired=bool(raw.get("include_expired", False)),
        sender=str(raw["sender"]) if isinstance(raw.get("sender"), str) else None,
        exclude_spam=True,
    )


def _to_evidence_from_dict(raw: Mapping[str, Any]) -> dict[str, Any]:
    return to_evidence_dict(
        domain=str(raw.get("domain", "news")),
        source_id=str(raw.get("source_id", "")),
        title=str(raw.get("title", "")),
        locator=str(raw.get("locator", "chunk:0")),
        content_hash=str(raw.get("content_hash", "")),
        canonical_url=str(raw["canonical_url"])
        if isinstance(raw.get("canonical_url"), str)
        else None,
        score=float(raw.get("score", 0.5)),
        excerpt=str(raw.get("excerpt", "")),
        published_at=str(raw["published_at"]) if isinstance(raw.get("published_at"), str) else None,
    )


class AssistantRuntime:
    """In-process Phase 4 Unified `StateGraph` runtime wired via `agent/contracts/`."""

    def __init__(
        self,
        *,
        settings: AgentSettings,
        chat_model: ChatModelPort,
        query_engine: OmniBriefQueryEngine,
        news_port: NewsPort,
        email_port: EmailReadPort,
        jobs_port: JobsPort,
        web_search_port: WebSearchPort,
        cv_port: CvPort | None = None,
        cv_llm: ChatModelPort | None = None,
        email_write_port: EmailWritePort | None = None,
        approval_port: ApprovalPort | None = None,
        approval_ttl_seconds: int = _DEFAULT_APPROVAL_TTL_SECONDS,
        tracer: LangSmithTracer | None = None,
        checkpointer: Any = None,
        enable_llm_subnodes: bool = False,
    ) -> None:
        self._settings = settings
        self._chat_model = chat_model
        self._query_engine = query_engine
        self._news_port = news_port
        self._email_port = email_port
        self._jobs_port = jobs_port
        self._web_search_port = web_search_port
        self._cv_port = cv_port
        self._cv_llm = cv_llm
        self._email_write_port = email_write_port
        self._approval_port = approval_port
        self._approval_ttl_seconds = max(30, approval_ttl_seconds)
        self._tracer = tracer or LangSmithTracer(settings=settings)
        self._checkpointer = checkpointer if checkpointer is not None else MemorySaver()
        sub_model = chat_model if enable_llm_subnodes else None
        self._intent_router = IntentRouter(chat_model=sub_model)
        self._grader = DocumentGrader(chat_model=sub_model)
        self._reranker = EvidenceReranker()
        self._rewriter = QueryRewriter(chat_model=sub_model)
        self._enable_llm_subnodes = enable_llm_subnodes

    def _build_toolset(
        self, *, actor: AgentActor, is_private: bool, allow_tavily: bool
    ) -> dict[str, StructuredTool]:
        allow_email_tools = (
            not self._settings.is_cloud_llm
        ) or self._settings.allow_cloud_for_email
        allow_cv_tools = (not self._settings.is_cloud_llm) or self._settings.allow_cloud_for_cv
        tools: list[StructuredTool] = [
            build_rag_search_tool(
                query_engine=self._query_engine,
                actor=actor,
                tracer=self._tracer,
                max_top_k=self._settings.max_rag_top_k,
            ),
            *build_news_tools(news_port=self._news_port, actor=actor, tracer=self._tracer),
            *build_jobs_tools(jobs_port=self._jobs_port, actor=actor, tracer=self._tracer),
        ]
        if allow_email_tools:
            tools.extend(
                build_email_read_tools(
                    email_port=self._email_port, actor=actor, tracer=self._tracer
                )
            )
            if self._email_write_port is not None:
                tools.extend(
                    build_email_write_tools(
                        email_write_port=self._email_write_port,
                        actor=actor,
                        tracer=self._tracer,
                    )
                )
        if allow_cv_tools and self._cv_port is not None:
            tools.extend(
                build_cv_tools(
                    cv_port=self._cv_port,
                    jobs_port=self._jobs_port,
                    actor=actor,
                    cv_llm=self._cv_llm,
                    tracer=self._tracer,
                )
            )
        if allow_tavily and not is_private and self._web_search_port.is_configured:
            tools.append(
                build_tavily_web_search_tool(
                    web_search=self._web_search_port,
                    actor=actor,
                    is_private=is_private,
                    tracer=self._tracer,
                )
            )
        return {tool.name: tool for tool in tools}

    def _compile_graph(self, *, actor: AgentActor) -> Any:
        builder: StateGraph[AssistantState] = StateGraph(AssistantState)

        def _node_domain_hint(state: AssistantState) -> str | None:
            raw_domains = state.get("intent", {}).get("domains")
            if isinstance(raw_domains, list):
                normalized = {str(d).lower() for d in raw_domains}
                if "email" in normalized:
                    return "email"
                if "cv" in normalized:
                    return "cv"
            return None

        async def intent_router_node(state: AssistantState) -> dict[str, Any]:
            question = str(state.get("current_question", "")).strip()
            async with self._tracer.trace_span(
                name="node.intent_router",
                run_type="chain",
                inputs={"query": question},
            ) as span:
                classified = await self._intent_router.classify(question)
                route_next = "clarify" if classified.needs_clarification else "memory"
                if "email" in classified.domains:
                    span.set_domain_hint("email")
                elif "cv" in classified.domains:
                    span.set_domain_hint("cv")
                span.set_outputs(
                    {
                        "task_type": classified.task_type,
                        "domains": list(classified.domains),
                        "is_private": classified.is_private,
                        "needs_clarification": classified.needs_clarification,
                        "route_next": route_next,
                    }
                )
            route_trace = [*state.get("route_trace", []), "intent_router"]
            return {
                "intent": {
                    "task_type": classified.task_type,
                    "domains": list(classified.domains),
                    "is_private": classified.is_private,
                    "needs_clarification": classified.needs_clarification,
                    "clarification_question": classified.clarification_question,
                },
                "route_trace": route_trace,
                "route_next": route_next,
            }

        async def clarification_node(state: AssistantState) -> dict[str, Any]:
            async with self._tracer.trace_span(
                name="node.clarification_node",
                run_type="chain",
                domain_hint=_node_domain_hint(state),
            ) as span:
                intent = state.get("intent", {})
                clarification = str(intent.get("clarification_question") or CLARIFICATION_PROMPT)
                messages = [
                    *state.get("messages", []),
                    {"role": "assistant", "content": clarification},
                ]
                span.set_outputs({"route_next": "end"})
            return {
                "messages": messages,
                "final_answer": clarification,
                "route_trace": [*state.get("route_trace", []), "clarification_node"],
                "route_next": "end",
            }

        async def memory_node(state: AssistantState) -> dict[str, Any]:
            async with self._tracer.trace_span(
                name="node.memory_node",
                run_type="chain",
                domain_hint=_node_domain_hint(state),
            ) as span:
                bounded, summary = _build_conversation_window_messages(
                    existing_messages=state.get("messages", []),
                    current_question=str(state.get("current_question", "")),
                    existing_summary=str(state.get("summary", "")),
                )
                span.set_outputs(
                    {
                        "window_messages": len(bounded),
                        "has_summary": bool(summary),
                        "route_next": "agent",
                    }
                )
            return {
                "messages": bounded,
                "summary": summary,
                "route_trace": [*state.get("route_trace", []), "memory_node"],
                "route_next": "agent",
            }

        async def agent_node(state: AssistantState) -> dict[str, Any]:
            step_count = int(state.get("step_count", 0)) + 1
            token_count = int(state.get("token_count", 0))
            intent = state.get("intent", {})
            is_private = bool(intent.get("is_private", False))
            raw_domains = intent.get("domains")
            domains = (
                {str(d).lower() for d in raw_domains} if isinstance(raw_domains, list) else set()
            )
            route_trace = [*state.get("route_trace", []), "agent_node"]
            node_domain = _node_domain_hint(state)

            async with self._tracer.trace_span(
                name="node.agent_node",
                run_type="chain",
                inputs={"step": step_count, "is_private": is_private},
                domain_hint=node_domain,
            ) as span:
                if step_count > _MAX_STEPS or token_count >= _MAX_TURN_TOKENS:
                    budget_reason = (
                        "Đạt giới hạn ngân sách token của lượt hỏi."
                        if token_count >= _MAX_TURN_TOKENS
                        else "Đạt giới hạn số bước xử lý."
                    )
                    missing = [*state.get("missing_info", []), budget_reason]
                    fallback_ans = (
                        state.get("final_answer")
                        or "Thiếu dữ liệu: đã đạt giới hạn ngân sách xử lý cho lượt hỏi này."
                    )
                    span.set_outputs({"route_next": "end", "token_count": token_count})
                    return {
                        "step_count": step_count,
                        "token_count": token_count,
                        "final_answer": fallback_ans,
                        "missing_info": missing,
                        "route_trace": route_trace,
                        "route_next": "end",
                    }

                # Privacy gate for cloud LLMs on Email / CV context
                if is_private and self._settings.is_cloud_llm:
                    touches_cv = "cv" in domains
                    touches_email = "email" in domains or not touches_cv
                    if touches_cv and not self._settings.allow_cloud_for_cv:
                        blocked_cv = (
                            "Không thể gửi dữ liệu Master CV lên model cloud vì "
                            "`AGENT_ALLOW_CLOUD_FOR_CV=false`. Hãy bật quyền trong `.env` "
                            "hoặc cấu hình model cục bộ."
                        )
                        span.set_outputs({"route_next": "end", "status": "blocked_private"})
                        return {
                            "step_count": step_count,
                            "final_answer": blocked_cv,
                            "missing_info": ["AGENT_ALLOW_CLOUD_FOR_CV=false"],
                            "messages": [
                                *state.get("messages", []),
                                {"role": "assistant", "content": blocked_cv},
                            ],
                            "route_trace": route_trace,
                            "route_next": "end",
                        }
                    if touches_email and not self._settings.allow_cloud_for_email:
                        blocked_email = (
                            "Không thể gửi dữ liệu Email riêng tư lên model cloud vì "
                            "`AGENT_ALLOW_CLOUD_FOR_EMAIL=false`. Hãy bật quyền trong `.env` "
                            "hoặc cấu hình model cục bộ."
                        )
                        span.set_outputs({"route_next": "end", "status": "blocked_private"})
                        return {
                            "step_count": step_count,
                            "final_answer": blocked_email,
                            "missing_info": ["AGENT_ALLOW_CLOUD_FOR_EMAIL=false"],
                            "messages": [
                                *state.get("messages", []),
                                {"role": "assistant", "content": blocked_email},
                            ],
                            "route_trace": route_trace,
                            "route_next": "end",
                        }

                web_count = int(state.get("web_search_count", 0))
                toolset = self._build_toolset(
                    actor=actor,
                    is_private=is_private,
                    allow_tavily=web_count < _MAX_WEB_SEARCHES,
                )
                tool_schemas = [to_openai_tool_schema(t) for t in toolset.values()]

                system_content = build_assistant_system_prompt(allow_web=not is_private)
                if state.get("summary"):
                    system_content += f"\n\nConversation Summary:\n{state['summary']}"

                llm_messages: list[dict[str, Any]] = [
                    {"role": "system", "content": system_content},
                    *state.get("messages", []),
                ]
                active_tools = (
                    tool_schemas if int(state.get("tool_call_count", 0)) < _MAX_TOOL_CALLS else None
                )
                async with self._tracer.trace_span(
                    name="llm.chat",
                    run_type="llm",
                    inputs={
                        "model": self._settings.llm_model,
                        "step": step_count,
                        "message_count": len(llm_messages),
                        "tool_count": len(active_tools or ()),
                    },
                    domain_hint=node_domain,
                ) as llm_span:
                    reply = await self._chat_model.complete(
                        messages=llm_messages,
                        tools=active_tools,
                        temperature=0.1,
                    )
                    llm_span.set_outputs(
                        {
                            "model": reply.model,
                            "latency_ms": reply.latency_ms,
                            "prompt_tokens": reply.prompt_tokens,
                            "completion_tokens": reply.completion_tokens,
                            "tool_calls": [tc.name for tc in reply.tool_calls],
                        }
                    )

                token_count += (reply.prompt_tokens or 0) + (reply.completion_tokens or 0)

                if reply.tool_calls and int(state.get("tool_call_count", 0)) < _MAX_TOOL_CALLS:
                    all_calls = [
                        {"id": tc.id, "name": tc.name, "arguments": dict(tc.arguments)}
                        for tc in reply.tool_calls
                    ]
                    high_impact = [c for c in all_calls if c["name"] in _HIGH_IMPACT_TOOLS]
                    normal_calls = [c for c in all_calls if c["name"] not in _HIGH_IMPACT_TOOLS]
                    queued_approval = high_impact[0] if high_impact else None
                    # Extra high-impact calls go to tools_node for a gate-guard response
                    extra_high_impact = high_impact[1:]
                    tools_pending = [*normal_calls, *extra_high_impact]

                    assistant_call_msg = {
                        "role": "assistant",
                        "content": reply.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {
                                    "name": tc.name,
                                    "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                                },
                            }
                            for tc in reply.tool_calls
                        ],
                    }
                    next_dest = "tools" if tools_pending else "approval_gate"
                    span.set_outputs(
                        {
                            "route_next": next_dest,
                            "tool_calls": [tc.name for tc in reply.tool_calls],
                            "token_count": token_count,
                        }
                    )
                    return {
                        "step_count": step_count,
                        "token_count": token_count,
                        "messages": [*state.get("messages", []), assistant_call_msg],
                        "pending_tool_calls": tools_pending,
                        "pending_approval_call": queued_approval,
                        "route_trace": route_trace,
                        "route_next": next_dest,
                    }

                answer_text = reply.content.strip() or (
                    "Thiếu dữ liệu: chưa tìm thấy bằng chứng đủ rõ để trả lời yêu cầu này."
                )
                span.set_outputs(
                    {
                        "route_next": "reflect",
                        "tool_calls": [],
                        "token_count": token_count,
                    }
                )
                return {
                    "step_count": step_count,
                    "token_count": token_count,
                    "final_answer": answer_text,
                    "messages": [
                        *state.get("messages", []),
                        {"role": "assistant", "content": answer_text},
                    ],
                    "pending_tool_calls": [],
                    "route_trace": route_trace,
                    "route_next": "reflect",
                }

        async def tools_node(state: AssistantState) -> dict[str, Any]:
            intent = state.get("intent", {})
            is_private = bool(intent.get("is_private", False))
            web_count = int(state.get("web_search_count", 0))
            tool_calls = list(state.get("pending_tool_calls", []))
            tool_call_count = int(state.get("tool_call_count", 0))
            evidence = list(state.get("evidence", []))
            attempted_queries = list(state.get("attempted_queries", []))
            missing_info = list(state.get("missing_info", []))
            messages = list(state.get("messages", []))
            draft_previews = list(state.get("draft_previews", []))

            toolset = self._build_toolset(actor=actor, is_private=is_private, allow_tavily=True)
            rag_triggered = False
            rag_empty = bool(state.get("rag_empty", False))
            last_rag_query = str(state.get("last_rag_query", ""))
            last_rag_filters = dict(state.get("last_rag_filters", {}))

            async with self._tracer.trace_span(
                name="node.tools_node",
                run_type="chain",
                inputs={"tool_names": [str(c.get("name", "")) for c in tool_calls]},
                domain_hint=_node_domain_hint(state),
            ) as span:
                for call in tool_calls:
                    if tool_call_count >= _MAX_TOOL_CALLS:
                        missing_info.append("Đạt giới hạn số lần gọi công cụ.")
                        break
                    name = str(call.get("name", ""))
                    call_id = str(call.get("id", f"call_{tool_call_count}"))
                    args = dict(call.get("arguments") or {})
                    tool_call_count += 1

                    if name == "tavily_web_search" and (
                        is_private or web_count >= _MAX_WEB_SEARCHES
                    ):
                        raw_out = json.dumps(
                            {"status": "blocked_private", "evidence": []}, ensure_ascii=False
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call_id,
                                "name": name,
                                "content": wrap_untrusted_tool_output(
                                    tool_name=name, payload_json=raw_out
                                ),
                            }
                        )
                        continue

                    if name == "rag_search_knowledge" and self._settings.is_cloud_llm:
                        disallowed: set[str] = set()
                        if not self._settings.allow_cloud_for_email:
                            disallowed.add("email")
                        if not self._settings.allow_cloud_for_cv:
                            disallowed.add("cv")
                        if disallowed:
                            raw_doms = args.get("domains")
                            if isinstance(raw_doms, list):
                                filtered_doms = [
                                    d for d in raw_doms if str(d).lower() not in disallowed
                                ]
                                if not filtered_doms:
                                    raw_out = json.dumps(
                                        {
                                            "status": "blocked_private",
                                            "error_message": (
                                                "Private Email/CV RAG blocked when cloud access "
                                                "is disabled."
                                            ),
                                            "evidence": [],
                                        },
                                        ensure_ascii=False,
                                    )
                                    messages.append(
                                        {
                                            "role": "tool",
                                            "tool_call_id": call_id,
                                            "name": name,
                                            "content": wrap_untrusted_tool_output(
                                                tool_name=name, payload_json=raw_out
                                            ),
                                        }
                                    )
                                    continue
                                args["domains"] = filtered_doms
                            else:
                                args["domains"] = [
                                    dom
                                    for dom in ("news", "jobs", "email", "cv")
                                    if dom not in disallowed
                                ]

                    tool_obj = toolset.get(name)
                    if tool_obj is None:
                        raw_out = json.dumps(
                            {"status": "error", "error_message": f"Unknown tool `{name}`"},
                            ensure_ascii=False,
                        )
                    else:
                        raw_out = str(await tool_obj.ainvoke(args))

                    if name == "tavily_web_search":
                        web_count += 1

                    try:
                        parsed = json.loads(raw_out)
                    except ValueError:
                        parsed = {}

                    if isinstance(parsed, dict):
                        raw_preview = parsed.get("draft_preview")
                        if isinstance(raw_preview, Mapping):
                            draft_previews.append(dict(raw_preview))
                        raw_ev = parsed.get("evidence")
                        if isinstance(raw_ev, list):
                            if name == "rag_search_knowledge":
                                rag_triggered = True
                                q_str = str(args.get("query") or state.get("current_question", ""))
                                last_rag_query = q_str
                                last_rag_filters = dict(args)
                                if q_str and q_str not in attempted_queries:
                                    attempted_queries.append(q_str)

                                from agent.contracts.rag import EvidenceReference

                                ref_objs: list[EvidenceReference] = []
                                for ev_item in raw_ev:
                                    if not isinstance(ev_item, Mapping):
                                        continue
                                    dom_raw = str(ev_item.get("domain", "news")).lower()
                                    dom: CorpusDomain = (
                                        dom_raw  # type: ignore[assignment]
                                        if dom_raw in {"news", "jobs", "email", "cv"}
                                        else "news"
                                    )
                                    try:
                                        from uuid import UUID

                                        src_uuid = UUID(str(ev_item.get("source_id")))
                                    except ValueError:
                                        continue
                                    ref_objs.append(
                                        EvidenceReference(
                                            domain=dom,
                                            source_id=src_uuid,
                                            title=str(ev_item.get("title", "")),
                                            locator=str(ev_item.get("locator", "chunk:0")),
                                            content_hash=str(ev_item.get("content_hash", "")),
                                            canonical_url=(
                                                str(ev_item["canonical_url"])
                                                if isinstance(ev_item.get("canonical_url"), str)
                                                else None
                                            ),
                                            score=float(ev_item.get("score", 0.5)),
                                            excerpt=str(ev_item.get("excerpt", "")),
                                            published_at=_parse_iso_dt(ev_item.get("published_at")),
                                        )
                                    )
                                graded = await self._grader.grade(query=q_str, candidates=ref_objs)
                                reranked = self._reranker.rerank(
                                    query=q_str, candidates=graded, top_k=5
                                )
                                rag_empty = len(reranked) == 0
                                filtered_dicts = [
                                    to_evidence_dict(
                                        domain=r.domain,
                                        source_id=str(r.source_id),
                                        title=r.title,
                                        locator=r.locator,
                                        content_hash=r.content_hash,
                                        canonical_url=r.canonical_url,
                                        score=r.score,
                                        excerpt=r.excerpt,
                                        published_at=(
                                            r.published_at.astimezone(UTC).isoformat()
                                            if r.published_at
                                            else None
                                        ),
                                    )
                                    for r in reranked
                                ]
                                evidence = _merge_evidence(evidence, filtered_dicts)
                                parsed["evidence"] = filtered_dicts
                                parsed["rag_empty"] = rag_empty
                                raw_out = json.dumps(parsed, ensure_ascii=False)
                            else:
                                ev_dicts = [
                                    _to_evidence_from_dict(ev_item)
                                    for ev_item in raw_ev
                                    if isinstance(ev_item, Mapping)
                                ]
                                evidence = _merge_evidence(evidence, ev_dicts)

                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": name,
                            "content": wrap_untrusted_tool_output(
                                tool_name=name, payload_json=raw_out
                            ),
                        }
                    )

                rewrite_count = int(state.get("rewrite_count", 0))
                next_route = "agent"
                if rag_triggered and rag_empty:
                    if rewrite_count < _MAX_REWRITES:
                        next_route = "rewrite"
                    elif not is_private and web_count < _MAX_WEB_SEARCHES:
                        next_route = "tavily"
                elif state.get("pending_approval_call") is not None:
                    next_route = "approval_gate"
                span.set_outputs(
                    {
                        "route_next": next_route,
                        "rag_empty": rag_empty,
                        "hit_count": len(evidence),
                    }
                )

            return {
                "messages": messages,
                "pending_tool_calls": [],
                "tool_call_count": tool_call_count,
                "web_search_count": web_count,
                "evidence": evidence,
                "draft_previews": draft_previews,
                "rag_empty": rag_empty,
                "last_rag_query": last_rag_query,
                "last_rag_filters": last_rag_filters,
                "attempted_queries": attempted_queries,
                "missing_info": missing_info,
                "route_trace": [*state.get("route_trace", []), "tools_node"],
                "route_next": next_route,
            }

        async def query_rewrite_node(state: AssistantState) -> dict[str, Any]:
            intent = state.get("intent", {})
            is_private = bool(intent.get("is_private", False))
            orig_query = str(state.get("last_rag_query") or state.get("current_question", ""))
            attempted = list(state.get("attempted_queries", []))
            async with self._tracer.trace_span(
                name="node.query_rewrite",
                run_type="chain",
                inputs={"rewrite_count": int(state.get("rewrite_count", 0))},
                domain_hint=_node_domain_hint(state),
            ) as span:
                rewritten = await self._rewriter.rewrite(
                    original_query=orig_query,
                    attempted_queries=attempted,
                    is_private=is_private,
                )
                attempted.append(rewritten)
                filters = _dict_to_rag_filters(state.get("last_rag_filters", {}))
                rag_res = await self._query_engine.query(
                    actor=actor, query=rewritten, filters=filters, top_k=5
                )
                graded = await self._grader.grade(query=rewritten, candidates=rag_res.evidence)
                reranked = self._reranker.rerank(query=rewritten, candidates=graded, top_k=5)
                evidence = list(state.get("evidence", []))
                rag_empty = len(reranked) == 0
                messages = list(state.get("messages", []))

                if not rag_empty:
                    ev_dicts = [
                        to_evidence_dict(
                            domain=r.domain,
                            source_id=str(r.source_id),
                            title=r.title,
                            locator=r.locator,
                            content_hash=r.content_hash,
                            canonical_url=r.canonical_url,
                            score=r.score,
                            excerpt=r.excerpt,
                            published_at=(
                                r.published_at.astimezone(UTC).isoformat()
                                if r.published_at
                                else None
                            ),
                        )
                        for r in reranked
                    ]
                    evidence = _merge_evidence(evidence, ev_dicts)
                    messages.append(
                        {
                            "role": "user",
                            "ephemeral_tool_evidence": True,
                            "content": wrap_untrusted_tool_output(
                                tool_name="query_rewrite",
                                payload_json=json.dumps(
                                    {"rewritten_query": rewritten, "evidence": ev_dicts},
                                    ensure_ascii=False,
                                ),
                            ),
                        }
                    )
                elif is_private:
                    messages.append(
                        {
                            "role": "user",
                            "ephemeral_tool_evidence": True,
                            "content": (
                                f"Query rewrite `{rewritten}` returned no internal Email/CV "
                                "results. Public web search is strictly forbidden; report missing "
                                "evidence."
                            ),
                        }
                    )

                web_count = int(state.get("web_search_count", 0))
                next_route = (
                    "tavily"
                    if (rag_empty and not is_private and web_count < _MAX_WEB_SEARCHES)
                    else "agent"
                )
                span.set_outputs(
                    {
                        "rag_empty": rag_empty,
                        "route_next": next_route,
                        "hit_count": len(reranked),
                    }
                )
            return {
                "rewrite_count": int(state.get("rewrite_count", 0)) + 1,
                "attempted_queries": attempted,
                "evidence": evidence,
                "rag_empty": rag_empty,
                "messages": messages,
                "route_trace": [*state.get("route_trace", []), "query_rewrite"],
                "route_next": next_route,
            }

        async def tavily_fallback_node(state: AssistantState) -> dict[str, Any]:
            intent = state.get("intent", {})
            is_private = bool(intent.get("is_private", False))
            web_count = int(state.get("web_search_count", 0))
            route_trace = [*state.get("route_trace", []), "tavily_fallback"]
            messages = list(state.get("messages", []))
            missing_info = list(state.get("missing_info", []))
            evidence = list(state.get("evidence", []))

            async with self._tracer.trace_span(
                name="node.tavily_fallback",
                run_type="tool",
                inputs={"web_search_count": web_count},
                domain_hint=_node_domain_hint(state),
            ) as span:
                if (
                    is_private
                    or web_count >= _MAX_WEB_SEARCHES
                    or not self._web_search_port.is_configured
                ):
                    missing_info.append("Không thể kích hoạt web search cho truy vấn hiện tại.")
                    span.set_outputs({"status": "blocked_or_exhausted", "route_next": "agent"})
                    return {
                        "missing_info": missing_info,
                        "route_trace": route_trace,
                        "route_next": "agent",
                    }

                query = str(
                    state.get("last_rag_query") or state.get("current_question", "")
                ).strip()
                try:
                    hits = await self._web_search_port.search(query=query, max_results=4)
                except Exception as exc:
                    logger.warning(
                        "tavily_fallback_failed", extra={"error_type": type(exc).__name__}
                    )
                    missing_info.append("Tavily web search tạm thời lỗi.")
                    span.set_error(type(exc).__name__)
                    return {
                        "web_search_count": web_count + 1,
                        "missing_info": missing_info,
                        "route_trace": route_trace,
                        "route_next": "agent",
                    }

                web_ev = [
                    to_evidence_dict(
                        domain="news",
                        source_id=str(actor.user_id),
                        title=hit.title,
                        locator=f"web:{idx + 1}",
                        content_hash=compute_content_hash(f"{hit.url}\n{hit.content}"),
                        canonical_url=hit.url,
                        score=hit.score,
                        excerpt=hit.content[:500],
                        published_at=hit.published_date,
                    )
                    for idx, hit in enumerate(hits)
                ]
                evidence = _merge_evidence(evidence, web_ev)
                messages.append(
                    {
                        "role": "user",
                        "ephemeral_tool_evidence": True,
                        "content": wrap_untrusted_tool_output(
                            tool_name="tavily_web_search",
                            payload_json=json.dumps(
                                {"query": query, "hits": len(web_ev), "evidence": web_ev},
                                ensure_ascii=False,
                            ),
                        ),
                    }
                )
                span.set_outputs({"hit_count": len(web_ev), "route_next": "agent"})
            return {
                "web_search_count": web_count + 1,
                "evidence": evidence,
                "messages": messages,
                "route_trace": route_trace,
                "route_next": "agent",
            }

        async def reflection_node(state: AssistantState) -> dict[str, Any]:
            reflection_count = int(state.get("reflection_count", 0))
            answer = str(state.get("final_answer", ""))
            evidence = list(state.get("evidence", []))
            route_trace = [*state.get("route_trace", []), "reflection_node"]
            node_domain = _node_domain_hint(state)

            async with self._tracer.trace_span(
                name="node.reflection_node",
                run_type="chain",
                inputs={"reflection_count": reflection_count},
                domain_hint=node_domain,
            ) as span:
                if reflection_count >= _MAX_REFLECTIONS:
                    span.set_outputs({"route_next": "end"})
                    return {"route_trace": route_trace, "route_next": "end"}

                lowered = answer.lower()
                acknowledges_missing = any(phrase in lowered for phrase in _MISSING_DATA_PHRASES)
                has_unverified_numbers = bool(_FACTUAL_NUMBER_RE.search(answer))

                # Deterministic gate: factual figures without any EvidenceReference fail grounding
                if not evidence and has_unverified_numbers and not acknowledges_missing:
                    critique = (
                        "Reflection: Câu trả lời đang nêu số liệu/mốc thời gian cụ thể nhưng "
                        "chưa có EvidenceReference hỗ trợ. Hãy gọi tool tra cứu trước hoặc "
                        "nêu Thiếu dữ liệu."
                    )
                    span.set_outputs({"route_next": "agent"})
                    return {
                        "reflection_count": reflection_count + 1,
                        "messages": [
                            *state.get("messages", []),
                            {"role": "system", "content": critique},
                        ],
                        "route_trace": route_trace,
                        "route_next": "agent",
                    }

                # Optional LLM reflection when explicitly enabled on non-private queries
                is_private = bool(state.get("intent", {}).get("is_private", False))
                if (
                    self._enable_llm_subnodes
                    and evidence
                    and not is_private
                    and self._chat_model.is_configured
                ):
                    # Only run when chat_model isn't a tiny exhausted scripted sequence
                    try:
                        ev_summary = "\n".join(
                            f"- [{e.get('domain')}] {e.get('title')}: "
                            f"{str(e.get('excerpt', ''))[:200]}"
                            for e in evidence[:6]
                        )
                        async with self._tracer.trace_span(
                            name="llm.reflection",
                            run_type="llm",
                            inputs={"model": self._settings.llm_model},
                            domain_hint=node_domain,
                        ) as llm_span:
                            resp = await self._chat_model.complete(
                                messages=[
                                    {"role": "system", "content": REFLECTION_SYSTEM_PROMPT},
                                    {
                                        "role": "user",
                                        "content": (
                                            f"Draft Answer:\n{answer}\n\nEvidence:\n{ev_summary}"
                                        ),
                                    },
                                ],
                                temperature=0.0,
                            )
                            llm_span.set_outputs(
                                {
                                    "model": resp.model,
                                    "latency_ms": resp.latency_ms,
                                    "prompt_tokens": resp.prompt_tokens,
                                    "completion_tokens": resp.completion_tokens,
                                }
                            )
                        parsed = json.loads(resp.content.strip())
                        if isinstance(parsed, dict) and parsed.get("passed") is False:
                            feedback = str(parsed.get("feedback") or "Bám sát bằng chứng hơn.")
                            span.set_outputs({"route_next": "agent"})
                            return {
                                "reflection_count": reflection_count + 1,
                                "messages": [
                                    *state.get("messages", []),
                                    {"role": "system", "content": f"Reflection: {feedback}"},
                                ],
                                "route_trace": route_trace,
                                "route_next": "agent",
                            }
                    except Exception as exc:
                        logger.debug(
                            "reflection_llm_skipped",
                            extra={"error_type": type(exc).__name__},
                        )

                span.set_outputs({"route_next": "end"})
            return {"route_trace": route_trace, "route_next": "end"}

        async def approval_gate_node(state: AssistantState) -> dict[str, Any]:
            call = state.get("pending_approval_call")
            messages = list(state.get("messages", []))
            route_trace = [*state.get("route_trace", []), "approval_gate"]
            if not isinstance(call, Mapping):
                return {
                    "pending_approval_call": None,
                    "route_trace": route_trace,
                    "route_next": "agent",
                }

            call_id = str(call.get("id") or "call_approval")
            tool_name = str(call.get("name") or "")
            raw_args = dict(call.get("arguments") or {})
            session_str = str(state.get("session_id") or actor.user_id)
            try:
                session_uuid = UUID(session_str)
            except ValueError:
                session_uuid = actor.user_id

            async with self._tracer.trace_span(
                name="node.approval_gate",
                run_type="chain",
                inputs={"tool_name": tool_name},
                domain_hint="email",
            ) as span:
                if self._email_write_port is None or self._approval_port is None:
                    err_json = json.dumps(
                        {
                            "status": "error",
                            "error_message": (
                                "Approval Gate or Gmail Write Port is not configured."
                            ),
                        },
                        ensure_ascii=False,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": tool_name,
                            "content": wrap_untrusted_tool_output(
                                tool_name=tool_name, payload_json=err_json
                            ),
                        }
                    )
                    span.set_outputs({"route_next": "agent", "status": "unavailable"})
                    return {
                        "messages": messages,
                        "pending_approval_call": None,
                        "route_trace": route_trace,
                        "route_next": "agent",
                    }

                # 1. Validate arguments & OAuth write scope before creating Approval Request
                try:
                    if tool_name == "send_email":
                        validated_send = SendEmailInput(**raw_args)
                        normalized_args: dict[str, Any] = validated_send.model_dump(mode="json")
                        required_scope_attr = "can_compose"
                    elif tool_name == "delete_email":
                        validated_del = DeleteEmailInput(**raw_args)
                        normalized_args = validated_del.model_dump(mode="json")
                        required_scope_attr = "can_modify"
                    else:
                        raise ValueError(f"Unsupported high-impact tool `{tool_name}`.")
                except (ValidationError, ValueError) as exc:
                    err_json = json.dumps(
                        {"status": "error", "error_message": str(exc)},
                        ensure_ascii=False,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": tool_name,
                            "content": wrap_untrusted_tool_output(
                                tool_name=tool_name, payload_json=err_json
                            ),
                        }
                    )
                    span.set_outputs({"route_next": "agent", "status": "invalid_args"})
                    return {
                        "messages": messages,
                        "pending_approval_call": None,
                        "route_trace": route_trace,
                        "route_next": "agent",
                    }

                cap = await self._email_write_port.get_write_capability(owner_id=actor.user_id)
                if not getattr(cap, required_scope_attr, False):
                    scope_json = json.dumps(
                        {
                            "status": "insufficient_scope",
                            "tool_name": tool_name,
                            "required_scopes": ["gmail.compose", "gmail.modify"],
                            "message": cap.write_scope_notice
                            or (
                                "Kết nối Gmail hiện tại chỉ có quyền đọc (`gmail.readonly`). "
                                "Vui lòng nâng cấp quyền OAuth Gmail trước khi thực hiện."
                            ),
                        },
                        ensure_ascii=False,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "name": tool_name,
                            "content": wrap_untrusted_tool_output(
                                tool_name=tool_name, payload_json=scope_json
                            ),
                        }
                    )
                    span.set_outputs({"route_next": "agent", "status": "insufficient_scope"})
                    return {
                        "messages": messages,
                        "pending_approval_call": None,
                        "route_trace": route_trace,
                        "route_next": "agent",
                    }

                # 2. Build idempotent preview & lock target_version BEFORE interrupt().
                # Replay during Command(resume=...) reuses existing row if idempotency_key matches,
                # so external deletion/changes while paused do NOT abort before interrupt().
                raw_idem = (
                    f"{actor.user_id}:{session_uuid}:"
                    f"{len(messages)}:{state.get('step_count', 0)}:{call_id}"
                )
                idem_key = hashlib.sha256(raw_idem.encode()).hexdigest()
                approval = await self._approval_port.get_approval_by_idempotency_key(
                    owner_id=actor.user_id,
                    idempotency_key=idem_key,
                )
                if approval is None:
                    target_version: str | None = None
                    preview: dict[str, Any]
                    try:
                        if tool_name == "send_email":
                            draft_id_arg = normalized_args.get("draft_id")
                            if isinstance(draft_id_arg, str) and draft_id_arg.strip():
                                live_draft = await self._email_write_port.get_draft(
                                    owner_id=actor.user_id, draft_id=draft_id_arg.strip()
                                )
                                target_version = live_draft.version_token
                                preview = {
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
                                }
                                normalized_args["to_emails"] = list(live_draft.to_emails)
                                normalized_args["cc_emails"] = list(live_draft.cc_emails)
                                normalized_args["bcc_emails"] = list(live_draft.bcc_emails)
                                normalized_args["subject"] = live_draft.subject
                                normalized_args["body_text"] = live_draft.body_text
                                normalized_args["thread_id"] = live_draft.thread_id
                            else:
                                preview = {
                                    "action_label": "Send Email",
                                    "draft_id": None,
                                    "draft_version": None,
                                    "thread_id": normalized_args.get("thread_id"),
                                    "to_emails": list(normalized_args.get("to_emails") or []),
                                    "cc_emails": list(normalized_args.get("cc_emails") or []),
                                    "bcc_emails": list(normalized_args.get("bcc_emails") or []),
                                    "subject": str(normalized_args.get("subject") or ""),
                                    "body_preview": str(normalized_args.get("body_text") or "")[
                                        :1500
                                    ],
                                    "attachments": list(normalized_args.get("attachments") or []),
                                }
                        else:
                            target_id = str(normalized_args.get("email_id_or_gmail_id") or "")
                            target_email = await self._email_write_port.get_email_for_action(
                                owner_id=actor.user_id,
                                email_id_or_gmail_id=target_id,
                            )
                            target_version = target_email.gmail_message_id
                            normalized_args["email_id_or_gmail_id"] = str(target_email.id)
                            preview = {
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
                            }
                    except Exception as exc:
                        raw_detail = getattr(exc, "detail", None)
                        err_detail = (
                            raw_detail
                            if isinstance(raw_detail, str) and raw_detail.strip()
                            else "Requested target could not be loaded."
                        )
                        err_json = json.dumps(
                            {"status": "error", "error_message": err_detail},
                            ensure_ascii=False,
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call_id,
                                "name": tool_name,
                                "content": wrap_untrusted_tool_output(
                                    tool_name=tool_name, payload_json=err_json
                                ),
                            }
                        )
                        span.set_outputs({"route_next": "agent", "status": "target_error"})
                        return {
                            "messages": messages,
                            "pending_approval_call": None,
                            "route_trace": route_trace,
                            "route_next": "agent",
                        }

                    args_hash = _canonical_json_hash(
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
                        run_id=f"{session_str}:{call_id}",
                        thread_id=session_str,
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

            decision_raw = interrupt(interrupt_payload)
            decision_map = (
                dict(decision_raw)
                if isinstance(decision_raw, Mapping)
                else {"action": str(decision_raw)}
            )
            action = str(decision_map.get("action", "reject")).strip().lower()
            dec_approval_id = decision_map.get("approval_id")
            approval_id_matches = dec_approval_id is None or str(dec_approval_id) == str(
                approval.id
            )
            verified_hash = _canonical_json_hash(
                {
                    "tool_name": approval.tool_name,
                    "args": dict(approval.args),
                    "target_version": approval.target_version,
                }
            )
            hash_intact = verified_hash == approval.args_hash
            if action == "approve" and approval_id_matches and hash_intact:
                return {
                    "approval_record": {
                        "approval_id": str(approval.id),
                        "tool_call_id": call_id,
                        "tool_name": approval.tool_name,
                        "args": dict(approval.args),
                        "args_hash": verified_hash,
                        "target_version": approval.target_version,
                        "idempotency_key": approval.idempotency_key,
                    },
                    "approval_decision": decision_map,
                    "pending_approval_call": None,
                    "route_trace": route_trace,
                    "route_next": "execute_approved",
                }

            if not hash_intact:
                reason = "Approval Request payload hash integrity check failed."
            elif not approval_id_matches:
                reason = "Approval decision ID mismatch."
            else:
                reason = str(decision_map.get("reason") or "Owner declined or approval expired.")
            if approval.status == "pending":
                await self._approval_port.mark_rejected(
                    owner_id=actor.user_id,
                    approval_id=approval.id,
                    reason=reason,
                )
            cancel_json = json.dumps(
                {
                    "status": "rejected",
                    "approval_id": str(approval.id),
                    "tool_name": approval.tool_name,
                    "message": reason,
                },
                ensure_ascii=False,
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": approval.tool_name,
                    "content": wrap_untrusted_tool_output(
                        tool_name=approval.tool_name, payload_json=cancel_json
                    ),
                }
            )
            return {
                "messages": messages,
                "approval_record": None,
                "approval_decision": decision_map,
                "pending_approval_call": None,
                "route_trace": route_trace,
                "route_next": "agent",
            }

        async def execute_approved_tool_node(state: AssistantState) -> dict[str, Any]:
            rec = state.get("approval_record")
            messages = list(state.get("messages", []))
            evidence = list(state.get("evidence", []))
            route_trace = [*state.get("route_trace", []), "execute_approved_tool"]
            if not isinstance(rec, Mapping):
                return {"route_trace": route_trace, "route_next": "agent"}

            call_id = str(rec.get("tool_call_id") or "call_approved")
            tool_name = str(rec.get("tool_name") or "")
            args = dict(rec.get("args") or {})
            args_hash = str(rec.get("args_hash") or "")
            target_version = (
                str(rec["target_version"]) if isinstance(rec.get("target_version"), str) else None
            )
            idempotency_key = str(rec.get("idempotency_key") or "")
            approval_uuid = UUID(str(rec.get("approval_id")))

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
                    return {"route_trace": route_trace, "route_next": "agent"}

                recomputed_hash = _canonical_json_hash(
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
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call_id,
                                "name": tool_name,
                                "content": wrap_untrusted_tool_output(
                                    tool_name=tool_name,
                                    payload_json=json.dumps(replay_payload, ensure_ascii=False),
                                ),
                            }
                        )
                        span.set_outputs({"status": "executed", "idempotent_replay": True})
                    else:
                        blocked_json = json.dumps(
                            {
                                "status": claim.approval.status,
                                "approval_id": str(approval_uuid),
                                "error_message": claim.reason
                                or f"Approval Request cannot execute ({claim.approval.status}).",
                            },
                            ensure_ascii=False,
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call_id,
                                "name": tool_name,
                                "content": wrap_untrusted_tool_output(
                                    tool_name=tool_name, payload_json=blocked_json
                                ),
                            }
                        )
                        span.set_outputs(
                            {"status": "blocked", "approval_status": claim.approval.status}
                        )
                    return {
                        "messages": messages,
                        "approval_record": None,
                        "route_trace": route_trace,
                        "route_next": "agent",
                    }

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
                                content_hash=compute_content_hash(
                                    f"sent:{sent.gmail_message_id}:{sent.thread_id}"
                                ),
                                canonical_url=(
                                    f"https://mail.google.com/mail/u/0/#sent/{sent.thread_id}"
                                ),
                                score=1.0,
                                excerpt=(
                                    "Email sent successfully "
                                    f"(gmail_message_id={sent.gmail_message_id}, "
                                    f"reconciled={sent.reconciled})."
                                ),
                            )
                            evidence = _merge_evidence(evidence, [ev_item])
                            exec_result: dict[str, Any] = {
                                "status": "ok",
                                "action_type": "send_email",
                                "approval_id": str(approval_uuid),
                                "gmail_message_id": sent.gmail_message_id,
                                "thread_id": sent.thread_id,
                                "reconciled": sent.reconciled,
                                "evidence": [ev_item],
                            }
                            tool_span.set_outputs(
                                {
                                    "status": "ok",
                                    "gmail_message_id": sent.gmail_message_id,
                                    "reconciled": sent.reconciled,
                                }
                            )
                        elif tool_name == "delete_email":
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
                                    "Moved to Gmail Trash "
                                    f"(trash_only=True, labels={list(trashed.label_ids)})."
                                ),
                            )
                            evidence = _merge_evidence(evidence, [ev_item])
                            exec_result = {
                                "status": "ok",
                                "action_type": "trash_email",
                                "approval_id": str(approval_uuid),
                                "gmail_message_id": trashed.gmail_message_id,
                                "thread_id": trashed.thread_id,
                                "trashed": True,
                                "trash_only": True,
                                "evidence": [ev_item],
                            }
                            tool_span.set_outputs(
                                {
                                    "status": "ok",
                                    "gmail_message_id": trashed.gmail_message_id,
                                    "trashed": True,
                                    "trash_only": True,
                                }
                            )
                        else:
                            raise ValueError(f"Unsupported approved tool `{tool_name}`.")

                        await self._approval_port.mark_executed(
                            owner_id=actor.user_id,
                            approval_id=approval_uuid,
                            result=exec_result,
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call_id,
                                "name": tool_name,
                                "content": wrap_untrusted_tool_output(
                                    tool_name=tool_name,
                                    payload_json=json.dumps(exec_result, ensure_ascii=False),
                                ),
                            }
                        )
                        span.set_outputs({"status": "executed", "approval_id": str(approval_uuid)})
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
                        fail_json = json.dumps(
                            {
                                "status": "failed",
                                "approval_id": str(approval_uuid),
                                "error_message": detail,
                            },
                            ensure_ascii=False,
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call_id,
                                "name": tool_name,
                                "content": wrap_untrusted_tool_output(
                                    tool_name=tool_name, payload_json=fail_json
                                ),
                            }
                        )
            return {
                "messages": messages,
                "evidence": evidence,
                "approval_record": None,
                "route_trace": route_trace,
                "route_next": "agent",
            }

        builder.add_node("intent_router", intent_router_node)
        builder.add_node("clarification_node", clarification_node)
        builder.add_node("memory_node", memory_node)
        builder.add_node("agent_node", agent_node)
        builder.add_node("tools_node", tools_node)
        builder.add_node("query_rewrite", query_rewrite_node)
        builder.add_node("tavily_fallback", tavily_fallback_node)
        builder.add_node("approval_gate", approval_gate_node)
        builder.add_node("execute_approved_tool", execute_approved_tool_node)
        builder.add_node("reflection_node", reflection_node)

        builder.add_edge(START, "intent_router")
        builder.add_conditional_edges(
            "intent_router",
            lambda s: str(s.get("route_next", "memory")),
            {"clarify": "clarification_node", "memory": "memory_node"},
        )
        builder.add_edge("clarification_node", END)
        builder.add_edge("memory_node", "agent_node")
        builder.add_conditional_edges(
            "agent_node",
            lambda s: str(s.get("route_next", "reflect")),
            {
                "tools": "tools_node",
                "approval_gate": "approval_gate",
                "reflect": "reflection_node",
                "end": END,
            },
        )
        builder.add_conditional_edges(
            "tools_node",
            lambda s: str(s.get("route_next", "agent")),
            {
                "rewrite": "query_rewrite",
                "tavily": "tavily_fallback",
                "approval_gate": "approval_gate",
                "agent": "agent_node",
            },
        )
        builder.add_conditional_edges(
            "query_rewrite",
            lambda s: str(s.get("route_next", "agent")),
            {"tavily": "tavily_fallback", "agent": "agent_node"},
        )
        builder.add_edge("tavily_fallback", "agent_node")
        builder.add_conditional_edges(
            "approval_gate",
            lambda s: str(s.get("route_next", "agent")),
            {"execute_approved": "execute_approved_tool", "agent": "agent_node"},
        )
        builder.add_edge("execute_approved_tool", "agent_node")
        builder.add_conditional_edges(
            "reflection_node",
            lambda s: str(s.get("route_next", "end")),
            {"agent": "agent_node", "end": END},
        )

        return builder.compile(checkpointer=self._checkpointer)

    async def astream_turn(
        self,
        *,
        actor: AgentActor,
        session_id: str,
        user_message: str,
    ) -> AsyncIterator[AssistantStreamEvent]:
        """Run one Assistant turn on `session_id` and stream typed progress & answer events."""
        if not actor.is_valid():
            yield AssistantStreamEvent(
                kind="error",
                data={"code": "AUTH_REQUIRED", "detail": "Valid Owner session is required."},
            )
            return

        cleaned_msg = user_message.strip()
        if not cleaned_msg:
            yield AssistantStreamEvent(
                kind="error",
                data={"code": "INVALID_INPUT", "detail": "Message must not be empty."},
            )
            return

        graph = self._compile_graph(actor=actor)
        config = {"configurable": {"thread_id": session_id}}
        initial_input: AssistantState = {
            "session_id": session_id,
            "current_question": cleaned_msg,
            "evidence": [],
            "draft_previews": [],
            "rag_empty": False,
            "last_rag_query": "",
            "last_rag_filters": {},
            "attempted_queries": [],
            "rewrite_count": 0,
            "web_search_count": 0,
            "reflection_count": 0,
            "step_count": 0,
            "tool_call_count": 0,
            "token_count": 0,
            "pending_tool_calls": [],
            "pending_approval_call": None,
            "approval_record": None,
            "approval_decision": None,
            "final_answer": "",
            "missing_info": [],
            "route_trace": [],
            "route_next": "memory",
        }

        lowered_q = cleaned_msg.lower()
        if any(k in lowered_q for k in _EMAIL_KEYWORDS):
            domain_hint: str | None = "email"
        elif any(k in lowered_q for k in _CV_KEYWORDS):
            domain_hint = "cv"
        else:
            domain_hint = None

        final_answer = ""
        final_evidence: list[dict[str, Any]] = []
        final_draft_previews: list[dict[str, Any]] = []
        final_missing: list[str] = []
        final_route: list[str] = []
        tool_calls_used: list[str] = []
        pending_approval: dict[str, Any] | None = None

        async with self._tracer.trace_span(
            name="assistant.turn",
            run_type="chain",
            inputs={"session_id": session_id, "query": cleaned_msg},
            domain_hint=domain_hint,
        ) as span:
            async with asyncio.timeout(_MAX_TURN_SECONDS):
                async for update in graph.astream(
                    initial_input, config=config, stream_mode="updates"
                ):
                    if not isinstance(update, Mapping):
                        continue
                    for node_name, node_state in update.items():
                        if str(node_name) == "__interrupt__" and isinstance(
                            node_state, (tuple, list)
                        ):
                            for intr in node_state:
                                raw_val = getattr(intr, "value", intr)
                                if isinstance(raw_val, Mapping):
                                    pending_approval = dict(raw_val)
                                    yield AssistantStreamEvent(
                                        kind="approval_required",
                                        data=pending_approval,
                                    )
                            continue
                        if not isinstance(node_state, Mapping):
                            continue
                        node_str = str(node_name)
                        yield AssistantStreamEvent(
                            kind="status",
                            data={"node": node_str, "message": f"Running {node_str}..."},
                        )
                        pending = node_state.get("pending_tool_calls")
                        if isinstance(pending, list):
                            for tc in pending:
                                if isinstance(tc, Mapping) and tc.get("name"):
                                    tname = str(tc["name"])
                                    tool_calls_used.append(tname)
                                    yield AssistantStreamEvent(
                                        kind="tool_call",
                                        data={"tool": tname, "status": "completed"},
                                    )
                        queued_approval = node_state.get("pending_approval_call")
                        if isinstance(queued_approval, Mapping) and queued_approval.get("name"):
                            tname = str(queued_approval["name"])
                            tool_calls_used.append(tname)
                            yield AssistantStreamEvent(
                                kind="tool_call",
                                data={"tool": tname, "status": "awaiting_approval"},
                            )
                        previews = node_state.get("draft_previews")
                        if isinstance(previews, list) and len(previews) > len(final_draft_previews):
                            for prev_item in previews[len(final_draft_previews) :]:
                                if isinstance(prev_item, Mapping):
                                    final_draft_previews.append(dict(prev_item))
                                    yield AssistantStreamEvent(
                                        kind="draft_preview",
                                        data=dict(prev_item),
                                    )
                        ev_list = node_state.get("evidence")
                        if isinstance(ev_list, list) and ev_list:
                            final_evidence = list(ev_list)
                            yield AssistantStreamEvent(
                                kind="evidence",
                                data={"evidence": final_evidence},
                            )
                        if (
                            isinstance(node_state.get("final_answer"), str)
                            and node_state["final_answer"]
                        ):
                            final_answer = str(node_state["final_answer"])
                        if isinstance(node_state.get("missing_info"), list):
                            final_missing = [str(x) for x in node_state["missing_info"]]
                        if isinstance(node_state.get("route_trace"), list):
                            final_route = [str(x) for x in node_state["route_trace"]]

            if pending_approval is not None and not final_answer:
                tname = str(pending_approval.get("tool_name") or "")
                if tname == "delete_email":
                    final_answer = (
                        "Yêu cầu chuyển Email vào Thùng rác (Trash) đang chờ xác nhận trong thẻ "
                        "**Approval Request** bên dưới."
                    )
                else:
                    final_answer = (
                        "Yêu cầu gửi Email đang chờ bạn kiểm tra và xác nhận trong thẻ "
                        "**Approval Request** bên dưới."
                    )

            if final_answer:
                yield AssistantStreamEvent(kind="token", data={"delta": final_answer})

            if (
                pending_approval is not None
                or any(
                    t
                    in {
                        "search_emails",
                        "get_email_thread",
                        "create_or_update_email_draft",
                        "label_or_archive_email",
                        "send_email",
                        "delete_email",
                    }
                    for t in tool_calls_used
                )
                or any(str(ev.get("domain", "")).lower() == "email" for ev in final_evidence)
            ):
                span.set_domain_hint("email")
            elif any(
                t in {"analyze_cv_match", "tailor_cv_for_job"} for t in tool_calls_used
            ) or any(str(ev.get("domain", "")).lower() == "cv" for ev in final_evidence):
                span.set_domain_hint("cv")

            turn_status = "awaiting_approval" if pending_approval is not None else "completed"
            done_payload = {
                "session_id": session_id,
                "status": turn_status,
                "answer": final_answer,
                "evidence": final_evidence,
                "missing_info": final_missing,
                "route_trace": final_route,
                "tool_calls": tool_calls_used,
                "pending_approval": pending_approval,
                "draft_previews": final_draft_previews,
            }
            span.set_outputs(
                {
                    "status": "awaiting_approval" if pending_approval is not None else "ok",
                    "route_trace": final_route,
                    "tool_calls": tool_calls_used,
                    "hit_count": len(final_evidence),
                    "evidence": final_evidence,
                    "approval_id": pending_approval.get("approval_id")
                    if pending_approval is not None
                    else None,
                }
            )
            yield AssistantStreamEvent(kind="done", data=done_payload)

    async def invoke_turn(
        self,
        *,
        actor: AgentActor,
        session_id: str,
        user_message: str,
    ) -> AssistantTurnResult:
        """Execute one Assistant turn to completion (or interrupt) and return structured result."""
        done_data: dict[str, Any] = {}
        async for ev in self.astream_turn(
            actor=actor, session_id=session_id, user_message=user_message
        ):
            if ev.kind == "done":
                done_data = ev.data
            elif ev.kind == "error":
                raise RuntimeError(str(ev.data.get("detail") or "Assistant run failed."))

        raw_pending = done_data.get("pending_approval")
        return AssistantTurnResult(
            session_id=session_id,
            answer=str(done_data.get("answer", "")),
            evidence=list(done_data.get("evidence", [])),
            missing_info=list(done_data.get("missing_info", [])),
            route_trace=list(done_data.get("route_trace", [])),
            tool_calls=list(done_data.get("tool_calls", [])),
            status=str(done_data.get("status", "completed")),
            pending_approval=dict(raw_pending) if isinstance(raw_pending, Mapping) else None,
            draft_previews=list(done_data.get("draft_previews", [])),
        )

    async def astream_resume_approval(
        self,
        *,
        actor: AgentActor,
        session_id: str,
        approval_id: str,
        decision: Literal["approve", "reject"],
        reason: str = "",
    ) -> AsyncIterator[AssistantStreamEvent]:
        """Resume an interrupted graph at `approval_gate` using `Command(resume=...)`."""
        if not actor.is_valid():
            yield AssistantStreamEvent(
                kind="error",
                data={"code": "AUTH_REQUIRED", "detail": "Valid Owner session is required."},
            )
            return

        graph = self._compile_graph(actor=actor)
        config = {"configurable": {"thread_id": session_id}}
        resume_payload = {
            "action": decision,
            "approval_id": approval_id,
            "reason": reason,
        }
        final_answer = ""
        final_evidence: list[dict[str, Any]] = []
        final_missing: list[str] = []
        final_route: list[str] = []
        tool_calls_used: list[str] = []
        next_pending_approval: dict[str, Any] | None = None

        async with self._tracer.trace_span(
            name="assistant.approval_resume",
            run_type="chain",
            inputs={
                "session_id": session_id,
                "approval_id": approval_id,
                "decision": decision,
            },
            domain_hint="email",
        ) as span:
            async with asyncio.timeout(_MAX_TURN_SECONDS):
                async for update in graph.astream(
                    Command(resume=resume_payload),
                    config=config,
                    stream_mode="updates",
                ):
                    if not isinstance(update, Mapping):
                        continue
                    for node_name, node_state in update.items():
                        if str(node_name) == "__interrupt__" and isinstance(
                            node_state, (tuple, list)
                        ):
                            for intr in node_state:
                                raw_val = getattr(intr, "value", intr)
                                if isinstance(raw_val, Mapping):
                                    next_pending_approval = dict(raw_val)
                                    yield AssistantStreamEvent(
                                        kind="approval_required",
                                        data=next_pending_approval,
                                    )
                            continue
                        if not isinstance(node_state, Mapping):
                            continue
                        node_str = str(node_name)
                        yield AssistantStreamEvent(
                            kind="status",
                            data={"node": node_str, "message": f"Running {node_str}..."},
                        )
                        ev_list = node_state.get("evidence")
                        if isinstance(ev_list, list) and ev_list:
                            final_evidence = list(ev_list)
                            yield AssistantStreamEvent(
                                kind="evidence",
                                data={"evidence": final_evidence},
                            )
                        if (
                            isinstance(node_state.get("final_answer"), str)
                            and node_state["final_answer"]
                        ):
                            final_answer = str(node_state["final_answer"])
                        if isinstance(node_state.get("missing_info"), list):
                            final_missing = [str(x) for x in node_state["missing_info"]]
                        if isinstance(node_state.get("route_trace"), list):
                            final_route = [str(x) for x in node_state["route_trace"]]

            if next_pending_approval is not None and not final_answer:
                final_answer = (
                    "Yêu cầu thao tác Email tiếp theo đang chờ bạn xác nhận trong thẻ "
                    "**Approval Request** bên dưới."
                )

            if final_answer:
                yield AssistantStreamEvent(kind="token", data={"delta": final_answer})

            done_status = "awaiting_approval" if next_pending_approval is not None else "completed"
            done_payload = {
                "session_id": session_id,
                "status": done_status,
                "answer": final_answer,
                "evidence": final_evidence,
                "missing_info": final_missing,
                "route_trace": final_route,
                "tool_calls": tool_calls_used,
                "approval_id": approval_id,
                "decision": decision,
                "pending_approval": next_pending_approval,
            }
            span.set_outputs(
                {
                    "status": "ok",
                    "decision": decision,
                    "approval_id": approval_id,
                    "route_trace": final_route,
                    "hit_count": len(final_evidence),
                }
            )
            yield AssistantStreamEvent(kind="done", data=done_payload)

    async def invoke_resume_approval(
        self,
        *,
        actor: AgentActor,
        session_id: str,
        approval_id: str,
        decision: Literal["approve", "reject"],
        reason: str = "",
    ) -> AssistantTurnResult:
        """Resume an interrupted Approval Request to completion and return structured result."""
        done_data: dict[str, Any] = {}
        async for ev in self.astream_resume_approval(
            actor=actor,
            session_id=session_id,
            approval_id=approval_id,
            decision=decision,
            reason=reason,
        ):
            if ev.kind == "done":
                done_data = ev.data
            elif ev.kind == "error":
                raise RuntimeError(str(ev.data.get("detail") or "Approval resume failed."))
        return AssistantTurnResult(
            session_id=session_id,
            answer=str(done_data.get("answer", "")),
            evidence=list(done_data.get("evidence", [])),
            missing_info=list(done_data.get("missing_info", [])),
            route_trace=list(done_data.get("route_trace", [])),
            tool_calls=list(done_data.get("tool_calls", [])),
            status=str(done_data.get("status", "completed")),
        )
