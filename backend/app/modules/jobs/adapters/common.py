"""Shared SSRF-safe HTTP request, jittered backoff, and VN field normalization helpers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin

import httpx

from app.infrastructure.http_safety import (
    RETRYABLE_STATUS_CODES,
    HostResolver,
    UnsafeOutboundUrlError,
    safe_http_get,
    sleep_backoff,
    validate_outbound_url,
)
from app.modules.jobs.domain import strip_diacritics

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class JobBoardHttpError(Exception):
    """Raised when an upstream Job Board HTTP call fails after bounded retries."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


async def safe_http_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    timeout_seconds: float,
    headers: dict[str, str],
    json_body: object | None = None,
    host_resolver: HostResolver | None = None,
    max_redirects: int = 5,
) -> httpx.Response:
    """Perform SSRF-validated HTTP GET/POST checking initial URL and every redirect hop."""
    if method.upper() == "GET" and json_body is None:
        return await safe_http_get(
            client,
            url,
            timeout_seconds=timeout_seconds,
            headers=headers,
            host_resolver=host_resolver,
            max_redirects=max_redirects,
        )

    current_url = await validate_outbound_url(url, host_resolver=host_resolver)
    for _ in range(max_redirects + 1):
        response = await client.request(
            method.upper(),
            current_url,
            timeout=timeout_seconds,
            follow_redirects=False,
            headers=headers,
            json=json_body,
        )
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                return response
            next_url = urljoin(current_url, location)
            current_url = await validate_outbound_url(next_url, host_resolver=host_resolver)
            continue
        return response
    raise UnsafeOutboundUrlError("Too many HTTP redirects on outbound request.")


async def http_request_with_retries(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    timeout_seconds: float,
    max_retries: int = 2,
    headers: dict[str, str] | None = None,
    json_body: object | None = None,
    host_resolver: HostResolver | None = None,
) -> httpx.Response:
    """Execute SSRF-safe HTTP request with bounded jittered exponential backoff (`IO-02`)."""
    request_headers = {"User-Agent": USER_AGENT, **(headers or {})}
    last_exc: Exception | None = None

    for attempt in range(max_retries + 1):
        try:
            response = await safe_http_request(
                client,
                method,
                url,
                timeout_seconds=timeout_seconds,
                headers=request_headers,
                json_body=json_body,
                host_resolver=host_resolver,
            )
            if response.status_code in RETRYABLE_STATUS_CODES and attempt < max_retries:
                await sleep_backoff(attempt, response.headers.get("Retry-After"))
                continue
            if response.status_code >= 400:
                raise JobBoardHttpError(
                    f"Job Board returned HTTP {response.status_code}.",
                    status_code=response.status_code,
                )
            return response
        except UnsafeOutboundUrlError as exc:
            raise JobBoardHttpError(
                f"Job Board URL rejected by outbound safety policy: {exc}"
            ) from exc
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt < max_retries:
                await sleep_backoff(attempt, None)
                continue
            raise JobBoardHttpError(
                f"Job Board HTTP request failed ({type(exc).__name__})."
            ) from exc

    raise JobBoardHttpError("Job Board HTTP request failed.") from last_exc


async def pick_safe_apply_url(
    candidates: Sequence[str | None],
    *,
    host_resolver: HostResolver | None = None,
) -> str | None:
    """Return the first non-empty outbound-safe URL or None."""
    for raw_url in candidates:
        if not raw_url:
            continue
        trimmed = raw_url.strip()
        if not trimmed:
            continue
        try:
            return await validate_outbound_url(trimmed, host_resolver=host_resolver)
        except UnsafeOutboundUrlError:
            continue
    return None


def parse_utc_datetime(value: object) -> datetime | None:
    """Parse ISO-8601, RFC 2822, common VN date formats, or epoch into UTC `datetime`."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 10_000_000_000:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=UTC)
        except (OSError, OverflowError, ValueError):
            return None

    text = str(value).strip()
    if not text:
        return None
    normalized = text.replace("Z", "+00:00") if text.endswith("Z") else text
    try:
        parsed_iso = datetime.fromisoformat(normalized)
        return (
            parsed_iso.replace(tzinfo=UTC)
            if parsed_iso.tzinfo is None
            else parsed_iso.astimezone(UTC)
        )
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue

    try:
        parsed_rfc = parsedate_to_datetime(text)
        return (
            parsed_rfc.replace(tzinfo=UTC)
            if parsed_rfc.tzinfo is None
            else parsed_rfc.astimezone(UTC)
        )
    except (TypeError, ValueError):
        return None


def coerce_positive_float(value: object) -> float | None:
    """Convert numeric values > 0 to float, treating 0/negative/NaN as None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        num = float(str(value).strip().replace(",", ""))
    except ValueError:
        return None
    return num if num > 0 else None


def join_description_sections(*sections: object) -> str:
    """Join non-empty job description/requirement/benefit sections cleanly."""
    parts: list[str] = []
    for section in sections:
        if isinstance(section, str) and section.strip():
            parts.append(section.strip())
    return "\n\n".join(parts)


def map_vn_work_mode(raw_value: str | None, *, is_remote: bool | None = None) -> str | None:
    """Map Vietnam/global native work-mode strings into canonical `WorkMode` values."""
    if raw_value:
        folded = strip_diacritics(raw_value).lower().strip()
        if "hybrid" in folded or "linh hoat" in folded:
            return "hybrid"
        if "remote" in folded or "tu xa" in folded or "wfh" in folded:
            return "remote"
        if (
            "onsite" in folded
            or "on-site" in folded
            or "van phong" in folded
            or "at office" in folded
        ):
            return "onsite"
    if is_remote is True:
        return "remote"
    return None


def map_vn_seniority(raw_value: str | None) -> str | None:
    """Map bilingual seniority labels into canonical `SeniorityLevel` values."""
    if not raw_value:
        return None
    folded = strip_diacritics(raw_value).lower().strip()
    if "intern" in folded or "thuc tap" in folded:
        return "intern"
    if any(tok in folded for tok in ("lead", "manager", "director", "head", "principal", "truong")):
        return "staff_lead"
    if "senior" in folded:
        return "senior"
    if "mid" in folded or "middle" in folded:
        return "mid"
    if any(tok in folded for tok in ("junior", "fresher", "entry", "moi tot nghiep")):
        return "junior"
    return None


def map_vn_employment_type(raw_value: str | None) -> str | None:
    """Map bilingual employment-type labels into canonical `EmploymentType` values."""
    if not raw_value:
        return None
    folded = strip_diacritics(raw_value).lower().strip()
    compact = folded.replace("-", "").replace("_", "").replace(" ", "")
    if "intern" in compact or "thuctap" in compact:
        return "internship"
    if "parttime" in compact or "banthoigian" in compact:
        return "part_time"
    if "contract" in compact or "freelance" in compact or "hopdong" in compact:
        return "contract"
    if "fulltime" in compact or "toanthoigian" in compact or "permanent" in compact:
        return "full_time"
    return None
