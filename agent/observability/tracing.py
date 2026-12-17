"""LangSmith tracing with mandatory TRACE-03 secret, Email, and Master CV redaction."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, cast
from uuid import UUID, uuid4

from agent.config import AgentSettings

logger = logging.getLogger("omnibrief.agent.observability")

_SECRET_INLINE_RE = re.compile(
    r"(?:gsk_[A-Za-z0-9]{8,}|lsv2_[A-Za-z0-9_]{8,}|AIza[0-9A-Za-z\-_]{10,}"
    r"|tvly-[A-Za-z0-9]{8,}|Bearer\s+[A-Za-z0-9\-_.=]{8,}|sk-[A-Za-z0-9]{10,}"
    r"|xoxb-[A-Za-z0-9\-]{8,}|ghp_[A-Za-z0-9]{8,})",
    re.IGNORECASE,
)
_SECRET_KEY_SUBSTRINGS = ("api_key", "authorization", "password", "secret", "credential")
_SECRET_KEY_SUFFIXES = ("_key", "_token", "_secret", "_password")
_ALWAYS_PRIVATE_KEYS = frozenset(
    {
        "body_clean",
        "snippet",
        "subject",
        "from_email",
        "from_name",
        "sender",
        "master_cv",
        "tailored_cv",
        "cv_content",
        "content_markdown",
        "tailored_markdown",
        "before",
        "after",
        "cv_evidence",
        "confirmed_facts",
        "master_cv_text",
        "raw_cv",
        "focus_notes",
        "raw_body",
        "draft_body",
        "to_emails",
        "cc_emails",
        "bcc_emails",
        "body_text",
        "proposed_body",
        "current_body",
        "proposed_subject",
        "current_subject",
        "preview_json",
        "args_json",
        "reason",
        "attachments",
        "body_preview",
        "draft_preview",
        "draft_previews",
        "pending_approval",
    }
)
_CONTEXTUAL_PRIVATE_KEYS = frozenset(
    {
        "excerpt",
        "chunk_text",
        "text",
        "title",
        "source_title",
        "query",
        "query_text",
        "content",
    }
)
_SAFE_STRUCTURAL_KEYS = frozenset(
    {
        "domain",
        "domains",
        "status",
        "retrieval_mode",
        "locator",
        "content_hash",
        "canonical_url",
        "embedding_version",
        "tool_name",
        "model",
        "run_type",
        "project",
        "work_mode",
        "job_status",
        "include_expired",
        "exclude_spam",
        "source_id",
        "owner_id",
        "chunk_index",
        "hit_count",
        "top_k",
        "rag_empty",
        "master_cv_hash",
        "job_posting_id",
        "matched_count",
        "gap_count",
        "diff_count",
        "overall_score",
        "confirmed_fact_count",
        "route_trace",
        "tool_calls",
        "latency_ms",
        "step",
        "message_count",
        "tool_count",
        "prompt_tokens",
        "completion_tokens",
        "token_count",
        "window_messages",
        "has_summary",
        "route_next",
        "task_type",
        "is_private",
        "needs_clarification",
        "rewrite_count",
        "web_search_count",
        "reflection_count",
        "tool_names",
        "approval_id",
        "approval_status",
        "args_hash",
        "draft_id",
        "draft_version",
        "base_version",
        "mode",
        "action_type",
        "gmail_message_id",
        "thread_id",
        "archived",
        "trashed",
        "reconciled",
        "added_labels",
        "removed_labels",
        "audit_id",
        "can_write",
        "can_compose",
        "can_modify",
        "required_scopes",
        "decision",
        "idempotent_replay",
        "trash_only",
    }
)
_PRIVATE_DOMAINS = frozenset({"email", "cv"})
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)


def _is_secret_key(key: str) -> bool:
    lowered = key.strip().lower()
    if any(sub in lowered for sub in _SECRET_KEY_SUBSTRINGS):
        return True
    return lowered == "token" or any(lowered.endswith(sfx) for sfx in _SECRET_KEY_SUFFIXES)


def _contains_secret_pattern(value: str) -> bool:
    return bool(_SECRET_INLINE_RE.search(value))


def redact_trace_payload(payload: Any, *, domain_hint: str | None = None) -> Any:
    """Recursively redact secrets and private Email/CV payloads per `TRACE-03`."""
    if payload is None or isinstance(payload, (bool, int, float)):
        return payload
    if isinstance(payload, UUID):
        return str(payload)
    if isinstance(payload, datetime):
        return payload.astimezone(UTC).isoformat()
    if isinstance(payload, str):
        if _contains_secret_pattern(payload):
            return "[REDACTED_SECRET]"
        if domain_hint in _PRIVATE_DOMAINS and not _UUID_RE.match(payload.strip()):
            return "[REDACTED_PRIVATE]"
        return payload
    if isinstance(payload, Mapping):
        raw_domain = payload.get("domain")
        effective_domain = (
            raw_domain.strip().lower()
            if isinstance(raw_domain, str) and raw_domain.strip()
            else domain_hint
        )
        filters_obj = payload.get("filters")
        domains_candidate = payload.get("domains")
        if domains_candidate is None and isinstance(filters_obj, Mapping):
            domains_candidate = filters_obj.get("domains")
        if effective_domain is None and isinstance(domains_candidate, Sequence):
            if not isinstance(domains_candidate, str):
                normalized = {str(d).strip().lower() for d in domains_candidate}
                for priv in ("email", "cv"):
                    if priv in normalized:
                        effective_domain = priv
                        break

        redacted: dict[str, Any] = {}
        for raw_key, val in payload.items():
            key = str(raw_key)
            lowered_key = key.strip().lower()
            if _is_secret_key(lowered_key):
                redacted[key] = "[REDACTED_SECRET]"
            elif lowered_key in _ALWAYS_PRIVATE_KEYS:
                redacted[key] = None if val is None else "[REDACTED_PRIVATE]"
            elif effective_domain in _PRIVATE_DOMAINS and lowered_key in _CONTEXTUAL_PRIVATE_KEYS:
                redacted[key] = None if val is None else "[REDACTED_PRIVATE]"
            elif lowered_key in _SAFE_STRUCTURAL_KEYS:
                if isinstance(val, str) and _contains_secret_pattern(val):
                    redacted[key] = "[REDACTED_SECRET]"
                else:
                    redacted[key] = redact_trace_payload(val, domain_hint=None)
            else:
                redacted[key] = redact_trace_payload(val, domain_hint=effective_domain)
        return redacted
    if isinstance(payload, Sequence) and not isinstance(payload, (bytes, bytearray)):
        return [redact_trace_payload(item, domain_hint=domain_hint) for item in payload]
    return str(payload)


@dataclass(frozen=True)
class _SpanContext:
    """Async contextvar record linking child LangSmith spans to their parent turn."""

    run_id: UUID
    trace_id: UUID
    dotted_order: str
    domain_hint: str | None = None


_CURRENT_SPAN: ContextVar[_SpanContext | None] = ContextVar("_omnibrief_current_span", default=None)


@dataclass(frozen=True)
class TraceEvent:
    """Redacted observability record captured during graph, RAG, or tool execution."""

    run_id: UUID
    name: str
    run_type: str
    project: str
    inputs: dict[str, Any]
    outputs: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    ended_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    trace_id: UUID | None = None
    parent_run_id: UUID | None = None
    dotted_order: str | None = None
    latency_ms: int = 0


class TraceSink(Protocol):
    """Sink receiving redacted trace spans (used for deterministic testing & evals)."""

    def emit(self, event: TraceEvent) -> None: ...


class InMemoryTraceSink:
    """Thread-safe in-memory TraceSink used in unit, seam, and evaluation checks."""

    def __init__(self) -> None:
        self.events: list[TraceEvent] = []

    def emit(self, event: TraceEvent) -> None:
        self.events.append(event)


class _LangSmithClientProtocol(Protocol):
    def create_run(self, **kwargs: Any) -> Any: ...

    def update_run(self, run_id: Any, **kwargs: Any) -> Any: ...


class _ActiveSpan:
    """Mutable handle allowing a caller to attach redacted outputs or errors before exit."""

    def __init__(self, *, domain_hint: str | None) -> None:
        self._domain_hint = domain_hint
        self.outputs: dict[str, Any] = {}
        self.metadata: dict[str, Any] = {}
        self.error: str | None = None

    def set_domain_hint(self, domain_hint: str | None) -> None:
        if domain_hint in _PRIVATE_DOMAINS:
            self._domain_hint = domain_hint

    def set_outputs(self, outputs: Mapping[str, Any]) -> None:
        redacted = redact_trace_payload(dict(outputs), domain_hint=self._domain_hint)
        if isinstance(redacted, dict):
            self.outputs = redacted

    def set_metadata(self, metadata: Mapping[str, Any]) -> None:
        redacted = redact_trace_payload(dict(metadata), domain_hint=self._domain_hint)
        if isinstance(redacted, dict):
            self.metadata = redacted

    def set_error(self, error_type: str) -> None:
        self.error = error_type


def _sanitize_error_text(exc: BaseException, *, domain_hint: str | None) -> str:
    err_type = type(exc).__name__
    if domain_hint in _PRIVATE_DOMAINS:
        return err_type
    detail = re.sub(r"\s+", " ", str(exc)).strip()[:240]
    if not detail:
        return err_type
    if _contains_secret_pattern(detail):
        return f"{err_type}: [REDACTED_SECRET]"
    return f"{err_type}: {detail}"


class LangSmithTracer:
    """LangSmith run tracer enforcing TRACE-03 redaction prior to export."""

    def __init__(
        self,
        *,
        settings: AgentSettings | None = None,
        sink: TraceSink | None = None,
        client: _LangSmithClientProtocol | None = None,
    ) -> None:
        self._settings = settings or AgentSettings(_env_file=None)
        self._sink = sink
        self._client = client
        self._client_initialized = client is not None

    @property
    def project(self) -> str:
        return self._settings.langsmith_project

    @property
    def is_cloud_export_enabled(self) -> bool:
        return self._settings.is_langsmith_enabled or self._client is not None

    def _get_client(self) -> _LangSmithClientProtocol | None:
        if self._client_initialized:
            return self._client
        self._client_initialized = True
        if not self._settings.is_langsmith_enabled or self._settings.langsmith_api_key is None:
            return None
        from langsmith import Client

        self._client = cast(
            _LangSmithClientProtocol,
            Client(
                api_url=self._settings.langsmith_endpoint,
                api_key=self._settings.langsmith_api_key.get_secret_value(),
            ),
        )
        return self._client

    @asynccontextmanager
    async def trace_span(
        self,
        *,
        name: str,
        run_type: str = "chain",
        inputs: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
        domain_hint: str | None = None,
    ) -> AsyncIterator[_ActiveSpan]:
        """Trace an async operation and emit nested redacted telemetry to Sink and LangSmith."""
        parent = _CURRENT_SPAN.get()
        effective_domain = (
            domain_hint
            if domain_hint is not None
            else (parent.domain_hint if parent is not None else None)
        )
        run_id = uuid4()
        started_at = datetime.now(UTC)
        segment = started_at.strftime("%Y%m%dT%H%M%S%fZ") + str(run_id)
        if parent is not None:
            trace_id = parent.trace_id
            parent_run_id: UUID | None = parent.run_id
            dotted_order = f"{parent.dotted_order}.{segment}"
        else:
            trace_id = run_id
            parent_run_id = None
            dotted_order = segment

        redacted_inputs_raw = redact_trace_payload(dict(inputs or {}), domain_hint=effective_domain)
        redacted_inputs = redacted_inputs_raw if isinstance(redacted_inputs_raw, dict) else {}
        redacted_meta_raw = redact_trace_payload(dict(metadata or {}), domain_hint=effective_domain)
        redacted_meta = redacted_meta_raw if isinstance(redacted_meta_raw, dict) else {}

        client = self._get_client()
        if client is not None:
            try:
                await asyncio.to_thread(
                    client.create_run,
                    id=run_id,
                    trace_id=trace_id,
                    parent_run_id=parent_run_id,
                    dotted_order=dotted_order,
                    name=name,
                    run_type=run_type,
                    project_name=self._settings.langsmith_project,
                    inputs=redacted_inputs,
                    start_time=started_at,
                    extra={"metadata": redacted_meta},
                )
            except Exception as exc:  # pragma: no cover - defensive telemetry fallback
                logger.warning(
                    "langsmith_create_run_failed",
                    extra={"run_name": name, "error_type": type(exc).__name__},
                )

        span = _ActiveSpan(domain_hint=effective_domain)
        span.metadata = dict(redacted_meta)
        token = _CURRENT_SPAN.set(
            _SpanContext(
                run_id=run_id,
                trace_id=trace_id,
                dotted_order=dotted_order,
                domain_hint=effective_domain,
            )
        )
        try:
            yield span
        except Exception as exc:
            if span.error is None:
                span.set_error(_sanitize_error_text(exc, domain_hint=span._domain_hint))
            raise
        finally:
            try:
                _CURRENT_SPAN.reset(token)
            except ValueError:
                _CURRENT_SPAN.set(parent)
            ended_at = datetime.now(UTC)
            latency_ms = max(0, int((ended_at - started_at).total_seconds() * 1000))
            span.metadata["latency_ms"] = latency_ms
            if self._sink is not None:
                self._sink.emit(
                    TraceEvent(
                        run_id=run_id,
                        name=name,
                        run_type=run_type,
                        project=self._settings.langsmith_project,
                        inputs=redacted_inputs,
                        outputs=span.outputs,
                        metadata=span.metadata,
                        error=span.error,
                        started_at=started_at,
                        ended_at=ended_at,
                        trace_id=trace_id,
                        parent_run_id=parent_run_id,
                        dotted_order=dotted_order,
                        latency_ms=latency_ms,
                    )
                )
            if client is not None:
                try:
                    await asyncio.to_thread(
                        client.update_run,
                        run_id,
                        trace_id=trace_id,
                        parent_run_id=parent_run_id,
                        dotted_order=dotted_order,
                        outputs=span.outputs,
                        end_time=ended_at,
                        error=span.error,
                        extra={"metadata": span.metadata},
                    )
                except Exception as exc:  # pragma: no cover - defensive telemetry fallback
                    logger.warning(
                        "langsmith_update_run_failed",
                        extra={"run_name": name, "error_type": type(exc).__name__},
                    )
