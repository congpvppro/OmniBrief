"""Groq / OpenAI-compatible ChatModel adapter with tool-calling support (`ADR-0010`)."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Sequence
from typing import Any

import httpx

from agent.config import AgentSettings
from agent.contracts.rag import ChatModelPort, ChatModelResponse, ToolCallRequest
from agent.models.backoff import post_json_with_retries

_THOUGHT_BLOCK_RE = re.compile(
    r"<(?:thought|think)>.*?</(?:thought|think)>\s*",
    flags=re.DOTALL | re.IGNORECASE,
)


def _strip_thought_blocks(raw_content: str) -> str:
    """Strip Gemma/reasoning `<thought>...</thought>` and `<think>...</think>` blocks."""
    return _THOUGHT_BLOCK_RE.sub("", raw_content).strip()


class AgentLlmError(RuntimeError):
    """Raised when the configured LLM provider fails or returns an invalid payload."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        error_detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.error_detail = error_detail


class GroqOpenAICompatibleChatModel:
    """Async ChatModel targeting Groq's OpenAI-compatible API (swappable to Ollama local)."""

    def __init__(
        self,
        *,
        settings: AgentSettings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._external_client = http_client

    @property
    def is_configured(self) -> bool:
        return self._settings.llm_api_key is not None

    async def _post_with_tool_use_recovery(
        self,
        *,
        endpoint: str,
        headers: dict[str, str],
        payload: dict[str, Any],
        has_tools: bool,
    ) -> dict[str, Any]:
        """Execute LLM request with bounded corrective retry on Groq `tool_use_failed` HTTP 400."""
        max_tool_retries = min(2, max(1, self._settings.llm_max_retries)) if has_tools else 0
        current_payload = dict(payload)
        current_messages = list(payload.get("messages", []))

        for attempt in range(max_tool_retries + 1):
            current_payload["messages"] = current_messages
            try:
                return await post_json_with_retries(
                    external_client=self._external_client,
                    endpoint=endpoint,
                    headers=headers,
                    payload=current_payload,
                    timeout_seconds=self._settings.llm_timeout_seconds,
                    max_retries=self._settings.llm_max_retries,
                    error_cls=AgentLlmError,
                    provider_label="LLM",
                )
            except AgentLlmError as exc:
                is_tool_use_failed = (
                    has_tools
                    and exc.status_code == 400
                    and exc.error_code == "tool_use_failed"
                    and attempt < max_tool_retries
                )
                if not is_tool_use_failed:
                    raise
                detail = exc.error_detail or "Tool call arguments did not match the tool schema."
                allowed_names = [
                    str(item.get("function", {}).get("name", ""))
                    for item in current_payload.get("tools", [])
                    if isinstance(item, dict) and isinstance(item.get("function"), dict)
                ]
                allowed_hint = (
                    f" Allowed tools: {', '.join(n for n in allowed_names if n)}."
                    if allowed_names
                    else ""
                )
                current_messages = [
                    *current_messages,
                    {
                        "role": "system",
                        "content": (
                            f"Your previous tool call failed validation (`tool_use_failed`: "
                            f"{detail}).{allowed_hint} Retry with valid tool arguments matching "
                            "the JSON schema, or answer directly without calling an invalid tool."
                        ),
                    },
                ]
        raise AgentLlmError("Exhausted tool_use_failed recovery attempts.")

    async def complete(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None = None,
        temperature: float = 0.1,
    ) -> ChatModelResponse:
        if self._settings.llm_api_key is None:
            raise AgentLlmError("LLM_API_KEY must be configured.")

        endpoint = f"{self._settings.llm_base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._settings.llm_api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self._settings.llm_model,
            "messages": list(messages),
            "temperature": temperature,
        }
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"

        started = time.perf_counter()
        raw = await self._post_with_tool_use_recovery(
            endpoint=endpoint,
            headers=headers,
            payload=payload,
            has_tools=bool(tools),
        )
        latency_ms = int((time.perf_counter() - started) * 1000)

        choices = raw.get("choices")
        if not isinstance(choices, list) or not choices:
            raise AgentLlmError("LLM response contained no choices.")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if not isinstance(message, dict):
            raise AgentLlmError("LLM choice missing message object.")

        content_raw = message.get("content")
        content = _strip_thought_blocks(content_raw) if isinstance(content_raw, str) else ""

        parsed_tool_calls: list[ToolCallRequest] = []
        raw_calls = message.get("tool_calls")
        if isinstance(raw_calls, list):
            for idx, item in enumerate(raw_calls):
                if not isinstance(item, dict):
                    continue
                fn = item.get("function")
                if not isinstance(fn, dict):
                    continue
                name = str(fn.get("name", "")).strip()
                if not name:
                    continue
                raw_args = fn.get("arguments", "{}")
                if isinstance(raw_args, str):
                    try:
                        decoded_args = json.loads(raw_args) if raw_args.strip() else {}
                    except ValueError as exc:
                        raise AgentLlmError(
                            f"Invalid JSON tool arguments returned for `{name}`."
                        ) from exc
                elif isinstance(raw_args, dict):
                    decoded_args = dict(raw_args)
                else:
                    decoded_args = {}
                if not isinstance(decoded_args, dict):
                    decoded_args = {}
                raw_extra = item.get("extra_content")
                extra_content = dict(raw_extra) if isinstance(raw_extra, dict) else None
                parsed_tool_calls.append(
                    ToolCallRequest(
                        id=str(item.get("id") or f"call_{idx}"),
                        name=name,
                        arguments=decoded_args,
                        extra_content=extra_content,
                    )
                )

        usage = raw.get("usage")
        prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        completion_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
        model_id = raw.get("model")
        return ChatModelResponse(
            content=content,
            model=model_id if isinstance(model_id, str) else self._settings.llm_model,
            tool_calls=tuple(parsed_tool_calls),
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens if isinstance(prompt_tokens, int) else None,
            completion_tokens=completion_tokens if isinstance(completion_tokens, int) else None,
        )


def create_chat_model(
    settings: AgentSettings,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> ChatModelPort:
    """Factory seam returning the configured ChatModelPort (Groq V1 or future Ollama local)."""
    return GroqOpenAICompatibleChatModel(settings=settings, http_client=http_client)
