"""OpenAI-compatible Chat Completions JSON adapter with timeouts and bounded retries."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.core.config import LlmSettings
from app.core.errors import LlmNotConfiguredError, LlmRateLimitError, LlmUpstreamError
from app.core.logging import log_event
from app.infrastructure.http_safety import RETRYABLE_STATUS_CODES, sleep_backoff

logger = logging.getLogger("omnibrief.llm")


class LlmOutputError(LlmUpstreamError):
    """Raised when the LLM returns malformed JSON or invalid structured fields."""


@dataclass(frozen=True)
class LlmJsonCompletion:
    """Validated JSON object completion returned by an OpenAI-compatible endpoint."""

    payload: dict[str, Any]
    model: str
    latency_ms: int
    prompt_tokens: int | None
    completion_tokens: int | None


class JsonLlmClient(Protocol):
    """Minimal port for requesting structured JSON completions."""

    async def complete_json(
        self,
        *,
        messages: Sequence[dict[str, str]],
        temperature: float = 0.1,
    ) -> LlmJsonCompletion: ...


_DURATION_TOKEN_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h)", re.IGNORECASE)


def _parse_duration_seconds(raw: str | None) -> float | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    try:
        numeric = float(cleaned)
    except ValueError:
        numeric = None
    if numeric is not None:
        return numeric if numeric >= 0 else None

    matches = _DURATION_TOKEN_RE.findall(cleaned)
    if not matches:
        return None
    total = 0.0
    consumed = 0
    for number_str, unit in matches:
        consumed += len(number_str) + len(unit)
        val = float(number_str)
        lowered = unit.lower()
        if lowered == "ms":
            total += val / 1000.0
        elif lowered == "s":
            total += val
        elif lowered == "m":
            total += val * 60.0
        elif lowered == "h":
            total += val * 3600.0
    if consumed != len(cleaned):
        return None
    return total


def parse_retry_after_seconds(headers: httpx.Headers) -> float | None:
    """Parse standard Retry-After or rate-limit reset duration headers in seconds."""
    for header_name in ("retry-after", "x-ratelimit-reset-tokens", "x-ratelimit-reset-requests"):
        parsed = _parse_duration_seconds(headers.get(header_name))
        if parsed is not None:
            return parsed
    return None


_parse_retry_after_seconds = parse_retry_after_seconds


class OpenAICompatibleLlmClient:
    """Async OpenAI-compatible client targeting Groq by default."""

    def __init__(self, *, settings: LlmSettings, http_client: httpx.AsyncClient) -> None:
        self._settings = settings
        self._client = http_client

    @property
    def is_configured(self) -> bool:
        return self._settings.api_key is not None

    async def complete_json(
        self,
        *,
        messages: Sequence[dict[str, str]],
        temperature: float = 0.1,
    ) -> LlmJsonCompletion:
        if self._settings.api_key is None:
            raise LlmNotConfiguredError(
                "LLM_API_KEY must be configured before curating news articles."
            )

        endpoint = f"{self._settings.base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._settings.api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        request_body = {
            "model": self._settings.model,
            "messages": list(messages),
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }

        started = time.perf_counter()
        response_data = await self._post_with_retries(endpoint, headers, request_body)
        latency_ms = int((time.perf_counter() - started) * 1000)

        choices = response_data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LlmOutputError("LLM response contained no completion choices.")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise LlmOutputError("LLM response contained empty message content.")

        parsed = _parse_json_object(content)
        usage = response_data.get("usage")
        prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        completion_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
        raw_model = response_data.get("model")
        model_id = raw_model if isinstance(raw_model, str) else self._settings.model

        return LlmJsonCompletion(
            payload=parsed,
            model=model_id,
            latency_ms=latency_ms,
            prompt_tokens=prompt_tokens if isinstance(prompt_tokens, int) else None,
            completion_tokens=completion_tokens if isinstance(completion_tokens, int) else None,
        )

    async def _post_with_retries(
        self,
        endpoint: str,
        headers: dict[str, str],
        body: dict[str, Any],
    ) -> dict[str, Any]:
        max_attempts = self._settings.max_retries + 1
        for attempt in range(max_attempts):
            try:
                response = await self._client.post(
                    endpoint,
                    headers=headers,
                    json=body,
                    timeout=self._settings.timeout_seconds,
                )
            except httpx.HTTPError as exc:
                if attempt < self._settings.max_retries:
                    await sleep_backoff(attempt, None)
                    continue
                log_event(
                    logger,
                    logging.ERROR,
                    "llm_transport_failed",
                    error_type=type(exc).__name__,
                )
                raise LlmUpstreamError("Failed to reach configured LLM provider.") from exc

            if response.status_code == 429:
                retry_after = _parse_retry_after_seconds(response.headers)
                if (
                    retry_after is not None and retry_after > 5.0
                ) or attempt >= self._settings.max_retries:
                    log_event(
                        logger,
                        logging.WARNING,
                        "llm_upstream_http_error",
                        status_code=response.status_code,
                        model=self._settings.model,
                        retry_after_seconds=retry_after,
                    )
                    raise LlmRateLimitError(
                        "LLM provider rate-limited completion request (HTTP 429).",
                        retry_after_seconds=retry_after,
                    )

            if (
                response.status_code in RETRYABLE_STATUS_CODES
                and attempt < self._settings.max_retries
            ):
                await sleep_backoff(attempt, response.headers.get("Retry-After"))
                continue

            if response.status_code >= 400:
                log_event(
                    logger,
                    logging.WARNING,
                    "llm_upstream_http_error",
                    status_code=response.status_code,
                    model=self._settings.model,
                )
                raise LlmUpstreamError(
                    f"LLM provider rejected completion request with HTTP {response.status_code}."
                )

            try:
                decoded = response.json()
            except ValueError as exc:
                raise LlmOutputError("LLM provider returned non-JSON HTTP payload.") from exc
            if not isinstance(decoded, dict):
                raise LlmOutputError("LLM provider JSON envelope must be an object.")
            return decoded

        raise LlmUpstreamError("Exhausted retries contacting configured LLM provider.")


_THOUGHT_BLOCK_RE = re.compile(
    r"<(?:thought|think)>.*?</(?:thought|think)>\s*",
    flags=re.DOTALL | re.IGNORECASE,
)


def _strip_thought_blocks(raw_content: str) -> str:
    """Remove leading or inline `<thought>...</thought>` / `<think>...</think>` blocks."""
    return _THOUGHT_BLOCK_RE.sub("", raw_content).strip()


def _parse_json_object(raw_content: str) -> dict[str, Any]:
    cleaned = _strip_thought_blocks(raw_content)
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`").removeprefix("json").strip()
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise LlmOutputError("LLM completion text was not valid JSON.") from exc
    if not isinstance(parsed, dict):
        raise LlmOutputError("LLM completion JSON must be an object.")
    return parsed
