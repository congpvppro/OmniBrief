"""Shared bounded HTTP retry, SSRF-safe GET, and timestamp helpers for news fetchers."""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

import httpx

from app.infrastructure.http_safety import (
    RETRYABLE_STATUS_CODES,
    HostResolver,
    UnsafeOutboundUrlError,
    safe_http_get,
    sleep_backoff,
)
from app.modules.news.ports import ScraperProvider

USER_AGENT = "OmniBrief/0.1 (+https://omnibrief.local)"


class SourceFetchError(Exception):
    """Raised when an upstream Source fails after bounded transient retries."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ScraperReauthRequiredError(SourceFetchError):
    """Raised when authenticated scraper cookies are missing, expired, or rejected."""

    def __init__(self, *, provider: ScraperProvider, reason: str) -> None:
        super().__init__(reason)
        self.provider = provider
        self.reason = reason


async def http_get_with_retries(
    client: httpx.AsyncClient,
    url: str,
    *,
    timeout_seconds: float,
    max_retries: int,
    headers: dict[str, str] | None = None,
    host_resolver: HostResolver | None = None,
) -> httpx.Response:
    """Perform SSRF-safe HTTP GET with bounded retries and exponential backoff."""
    request_headers = {"User-Agent": USER_AGENT, **(headers or {})}
    last_exc: Exception | None = None

    for attempt in range(max_retries + 1):
        try:
            response = await safe_http_get(
                client,
                url,
                timeout_seconds=timeout_seconds,
                headers=request_headers,
                host_resolver=host_resolver,
            )
            if response.status_code in RETRYABLE_STATUS_CODES and attempt < max_retries:
                await sleep_backoff(attempt, response.headers.get("Retry-After"))
                continue
            if response.status_code >= 400:
                raise SourceFetchError(
                    f"Upstream Source returned HTTP {response.status_code}.",
                    status_code=response.status_code,
                )
            return response
        except UnsafeOutboundUrlError as exc:
            raise SourceFetchError("Upstream Source URL failed outbound safety check.") from exc
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt < max_retries:
                await sleep_backoff(attempt, None)
                continue
            raise SourceFetchError("Failed to fetch upstream Source.") from exc

    raise SourceFetchError("Failed to fetch upstream Source.") from last_exc


def parse_utc_timestamp(raw: str | int | float | None) -> datetime:
    """Parse ISO-8601, RFC 2822, or UNIX epoch timestamps into timezone-aware UTC."""
    if raw is None or raw == "":
        return datetime.now(UTC)
    if isinstance(raw, int | float):
        try:
            return datetime.fromtimestamp(float(raw), tz=UTC)
        except (OSError, OverflowError, ValueError):
            return datetime.now(UTC)

    text = str(raw).strip()
    if not text:
        return datetime.now(UTC)
    try:
        parsed = parsedate_to_datetime(text)
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except (TypeError, ValueError):
        pass
    try:
        normalized = text.replace("Z", "+00:00") if text.endswith("Z") else text
        parsed_iso = datetime.fromisoformat(normalized)
        return (
            parsed_iso.replace(tzinfo=UTC)
            if parsed_iso.tzinfo is None
            else parsed_iso.astimezone(UTC)
        )
    except ValueError:
        return datetime.now(UTC)


def coerce_int(value: object, default: int = 0) -> int:
    """Safely convert numeric or comma-formatted string values into integers."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if cleaned.isdigit():
            return int(cleaned)
    return default
