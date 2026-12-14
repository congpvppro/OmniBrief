"""Groq / OpenAI-compatible ChatModel adapter with tool-calling support (`ADR-0010`)."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from typing import Any

import httpx

from agent.config import AgentSettings
from agent.contracts.rag import ChatModelPort, ChatModelResponse, ToolCallRequest
from agent.models.backoff import post_json_with_retries


class AgentLlmError(RuntimeError):
    """Raised when the configured LLM provider fails or returns an invalid payload."""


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
        raw = await post_json_with_retries(
            external_client=self._external_client,
            endpoint=endpoint,
            headers=headers,
            payload=payload,
            timeout_seconds=self._settings.llm_timeout_seconds,
            max_retries=self._settings.llm_max_retries,
            error_cls=AgentLlmError,
            provider_label="LLM",
        )
        latency_ms = int((time.perf_counter() - started) * 1000)

        choices = raw.get("choices")
        if not isinstance(choices, list) or not choices:
            raise AgentLlmError("LLM response contained no choices.")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if not isinstance(message, dict):
            raise AgentLlmError("LLM choice missing message object.")

        content_raw = message.get("content")
        content = content_raw if isinstance(content_raw, str) else ""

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
                parsed_tool_calls.append(
                    ToolCallRequest(
                        id=str(item.get("id") or f"call_{idx}"),
                        name=name,
                        arguments=decoded_args,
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
