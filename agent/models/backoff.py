"""Bounded jittered retry backoff and shared JSON HTTP POST utilities."""

from __future__ import annotations

import asyncio
import random
import re
from typing import Any

import httpx

RETRYABLE_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

_SECRET_PATTERN = re.compile(
    r"(?:Bearer\s+[A-Za-z0-9._\-]+|\b(?:gsk|sk|lsv2|tvly|AIza)[A-Za-z0-9_\-]{6,})",
    re.IGNORECASE,
)


def _sanitize_error_detail(raw: str, *, max_len: int = 300) -> str:
    cleaned = _SECRET_PATTERN.sub("[REDACTED_SECRET]", raw)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > max_len:
        return cleaned[: max_len - 3] + "..."
    return cleaned


def _extract_provider_error(response: httpx.Response) -> tuple[str | None, str | None]:
    """Extract sanitized `(error_code, error_message)` from OpenAI/Groq/Gemini JSON errors."""
    try:
        decoded = response.json()
    except ValueError:
        return None, None
    if isinstance(decoded, list) and decoded and isinstance(decoded[0], dict):
        decoded = decoded[0]
    if not isinstance(decoded, dict):
        return None, None
    err_obj = decoded.get("error")
    if not isinstance(err_obj, dict):
        return None, None
    raw_code = err_obj.get("code")
    raw_msg = err_obj.get("message")
    code = _sanitize_error_detail(str(raw_code), max_len=64) if raw_code else None
    msg = _sanitize_error_detail(str(raw_msg), max_len=300) if raw_msg else None
    return code, msg


async def sleep_jittered_backoff(attempt: int, retry_after_header: str | None = None) -> None:
    """Sleep for a bounded exponential delay with small jitter before retrying HTTP calls."""
    base_delay = min(8.0, 0.4 * (2**attempt))
    if retry_after_header is not None:
        try:
            parsed = float(retry_after_header.strip())
        except ValueError:
            parsed = -1.0
        if parsed >= 0.0:
            base_delay = min(15.0, parsed)
    jitter = random.uniform(0.0, 0.25)  # noqa: S311
    await asyncio.sleep(base_delay + jitter)


async def post_json_with_retries(
    *,
    external_client: httpx.AsyncClient | None,
    endpoint: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: float,
    max_retries: int,
    error_cls: type[RuntimeError],
    provider_label: str,
) -> dict[str, Any]:
    """Execute an OpenAI-compatible JSON POST with explicit timeout and bounded retries."""
    if external_client is not None:
        return await _send_loop(
            client=external_client,
            endpoint=endpoint,
            headers=headers,
            payload=payload,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            error_cls=error_cls,
            provider_label=provider_label,
        )
    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
        return await _send_loop(
            client=client,
            endpoint=endpoint,
            headers=headers,
            payload=payload,
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            error_cls=error_cls,
            provider_label=provider_label,
        )


async def _send_loop(
    *,
    client: httpx.AsyncClient,
    endpoint: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: float,
    max_retries: int,
    error_cls: type[RuntimeError],
    provider_label: str,
) -> dict[str, Any]:
    max_attempts = max_retries + 1
    for attempt in range(max_attempts):
        try:
            response = await client.post(
                endpoint,
                headers=headers,
                json=payload,
                timeout=timeout_seconds,
            )
        except httpx.HTTPError as exc:
            if attempt < max_retries:
                await sleep_jittered_backoff(attempt)
                continue
            raise error_cls(f"Failed to contact {provider_label} provider.") from exc

        if response.status_code in RETRYABLE_HTTP_STATUS_CODES and attempt < max_retries:
            await sleep_jittered_backoff(attempt, response.headers.get("Retry-After"))
            continue

        if response.status_code >= 400:
            error_code, error_detail = _extract_provider_error(response)
            parts = [f"{provider_label} provider returned HTTP {response.status_code}"]
            if error_code:
                parts.append(f"({error_code})")
            summary = " ".join(parts)
            if error_detail:
                summary = f"{summary}: {error_detail}"
            else:
                summary = f"{summary}."
            http_err = error_cls(summary)
            http_err.status_code = response.status_code  # type: ignore[attr-defined]
            http_err.error_code = error_code  # type: ignore[attr-defined]
            http_err.error_detail = error_detail  # type: ignore[attr-defined]
            raise http_err

        decoded = response.json()
        if not isinstance(decoded, dict):
            raise error_cls(f"{provider_label} response must be a JSON object.")
        return decoded

    raise error_cls(f"Exhausted retries contacting {provider_label} provider.")
