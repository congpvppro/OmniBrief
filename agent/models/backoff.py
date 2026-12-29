"""Bounded jittered retry backoff and shared JSON HTTP POST utilities."""

from __future__ import annotations

import asyncio
import random
from typing import Any

import httpx

RETRYABLE_HTTP_STATUS_CODES = frozenset({429, 500, 502, 503, 504})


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
            raise error_cls(f"{provider_label} provider returned HTTP {response.status_code}.")

        decoded = response.json()
        if not isinstance(decoded, dict):
            raise error_cls(f"{provider_label} response must be a JSON object.")
        return decoded

    raise error_cls(f"Exhausted retries contacting {provider_label} provider.")
