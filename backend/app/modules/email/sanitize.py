"""Framework-free Gmail MIME extraction and HTML-to-plain-text sanitization."""

from __future__ import annotations

import base64
import html
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser

_IGNORED_CONTAINER_TAGS = frozenset(
    {"script", "style", "head", "title", "noscript", "svg", "iframe", "object"}
)
_BLOCK_BREAK_TAGS = frozenset(
    {
        "p",
        "div",
        "li",
        "tr",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "blockquote",
        "section",
        "article",
        "header",
        "footer",
        "table",
    }
)
_HORIZONTAL_WS_RE = re.compile(r"[^\S\n]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_COLLAPSE_ALL_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class ParsedGmailMessage:
    """Normalized, sanitized Gmail message ready for PostgreSQL persistence."""

    gmail_message_id: str
    thread_id: str
    from_name: str
    from_email: str
    from_domain: str
    subject: str
    snippet: str
    body_clean: str
    received_at: datetime
    has_unsubscribe: bool
    gmail_is_unread: bool


class _PlainTextHtmlExtractor(HTMLParser):
    """Stdlib HTMLParser stripping scripts/styles/images/comments/hrefs into plain text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._ignored_stack: list[str] = []
        self._in_pre_depth: int = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        _ = attrs
        lowered = tag.lower()
        if lowered in _IGNORED_CONTAINER_TAGS:
            self._ignored_stack.append(lowered)
            return
        if self._ignored_stack or lowered == "img":
            return
        if lowered == "pre":
            self._in_pre_depth += 1
            self._chunks.append("\n")
            return
        if lowered == "br" or lowered in _BLOCK_BREAK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if self._ignored_stack:
            if lowered in _IGNORED_CONTAINER_TAGS:
                for idx in range(len(self._ignored_stack) - 1, -1, -1):
                    if self._ignored_stack[idx] == lowered:
                        del self._ignored_stack[idx:]
                        break
            return
        if lowered == "pre":
            self._in_pre_depth = max(0, self._in_pre_depth - 1)
            self._chunks.append("\n")
            return
        if lowered in _BLOCK_BREAK_TAGS:
            self._chunks.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        _ = attrs
        lowered = tag.lower()
        if self._ignored_stack or lowered in _IGNORED_CONTAINER_TAGS or lowered == "img":
            return
        if lowered == "br":
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._ignored_stack and data:
            if self._in_pre_depth > 0:
                self._chunks.append(data)
            else:
                self._chunks.append(_COLLAPSE_ALL_WS_RE.sub(" ", data))

    def handle_comment(self, data: str) -> None:
        _ = data

    def text(self) -> str:
        return "".join(self._chunks)


def normalize_plain_text(raw_text: str) -> str:
    """Normalize CRLF/spaces/blank lines while preserving paragraph structure."""
    unified = raw_text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    lines = [_HORIZONTAL_WS_RE.sub(" ", line).strip() for line in unified.split("\n")]
    collapsed = _MULTI_NEWLINE_RE.sub("\n\n", "\n".join(lines))
    return collapsed.strip()


def sanitize_html_to_text(raw_html: str) -> str:
    """Strip HTML tags, scripts, styles, images, comments, and href URLs to plain text."""
    if not raw_html:
        return ""
    extractor = _PlainTextHtmlExtractor()
    extractor.feed(raw_html)
    extractor.close()
    return normalize_plain_text(extractor.text())


def build_snippet(body_clean: str, *, fallback_snippet: str = "", max_chars: int = 2000) -> str:
    """Build a single-line plain-text snippet bounded to `max_chars`."""
    source = body_clean or html.unescape(fallback_snippet)
    collapsed = _COLLAPSE_ALL_WS_RE.sub(" ", source).strip()
    if len(collapsed) <= max_chars:
        return collapsed
    if max_chars <= 0:
        return ""
    trimmed = collapsed[:max_chars].rstrip()
    if " " in trimmed:
        word_trimmed = trimmed.rsplit(" ", 1)[0].rstrip()
        if word_trimmed:
            return word_trimmed
    return trimmed


def parse_from_header(raw_from: str) -> tuple[str, str, str]:
    """Parse RFC 5322 From header into `(from_name, from_email, from_domain)`."""
    display_name, email_addr = parseaddr(raw_from)
    cleaned_name = display_name.strip().strip('"').strip()
    cleaned_email = email_addr.strip().lower()
    if not cleaned_email and "@" in raw_from:
        cleaned_email = raw_from.strip().lower()
    domain = cleaned_email.rsplit("@", 1)[1] if "@" in cleaned_email else ""
    return cleaned_name, cleaned_email, domain


def _decode_base64url(data: object) -> str:
    if not isinstance(data, str) or not data:
        return ""
    padded = data + "=" * ((4 - len(data) % 4) % 4)
    try:
        raw_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        return ""
    return raw_bytes.decode("utf-8", errors="replace")


def _extract_mime_bodies(part: Mapping[str, object]) -> tuple[list[str], list[str]]:
    """Collect `(plain_parts, html_parts)` recursively from a Gmail MIME payload."""
    mime_type = str(part.get("mimeType") or "").lower()
    body = part.get("body")
    body_data = body.get("data") if isinstance(body, Mapping) else None

    if mime_type == "text/plain":
        decoded = _decode_base64url(body_data)
        return ([decoded] if decoded else [], [])
    if mime_type == "text/html":
        decoded = _decode_base64url(body_data)
        return ([], [decoded] if decoded else [])

    plain_parts: list[str] = []
    html_parts: list[str] = []
    sub_parts = part.get("parts")
    if isinstance(sub_parts, Sequence) and not isinstance(sub_parts, (str, bytes)):
        for sub in sub_parts:
            if isinstance(sub, Mapping):
                sub_plain, sub_html = _extract_mime_bodies(sub)
                plain_parts.extend(sub_plain)
                html_parts.extend(sub_html)
    return plain_parts, html_parts


def _extract_headers(payload: Mapping[str, object]) -> dict[str, str]:
    headers: dict[str, str] = {}
    raw_headers = payload.get("headers")
    if not isinstance(raw_headers, Sequence) or isinstance(raw_headers, (str, bytes)):
        return headers
    for entry in raw_headers:
        if not isinstance(entry, Mapping):
            continue
        name = entry.get("name")
        value = entry.get("value")
        if isinstance(name, str) and isinstance(value, str):
            headers[name.strip().lower()] = value
    return headers


def _parse_received_at(raw_message: Mapping[str, object], headers: Mapping[str, str]) -> datetime:
    internal_ms = raw_message.get("internalDate")
    if isinstance(internal_ms, (str, int)) and str(internal_ms).strip().isdigit():
        return datetime.fromtimestamp(int(str(internal_ms).strip()) / 1000.0, tz=UTC)

    date_hdr = headers.get("date")
    if date_hdr:
        try:
            parsed = parsedate_to_datetime(date_hdr)
            return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
        except (TypeError, ValueError):
            pass
    return datetime.now(UTC)


def parse_gmail_message(
    raw_message: Mapping[str, object],
    *,
    snippet_max_chars: int = 2000,
) -> ParsedGmailMessage:
    """Extract metadata and sanitized plain-text body/snippet from a Gmail API message."""
    gmail_message_id = str(raw_message.get("id") or "")
    thread_id = str(raw_message.get("threadId") or gmail_message_id)
    raw_labels = raw_message.get("labelIds")
    labels = (
        {str(label) for label in raw_labels}
        if isinstance(raw_labels, Sequence) and not isinstance(raw_labels, (str, bytes))
        else set()
    )

    payload = raw_message.get("payload")
    payload_map: Mapping[str, object] = payload if isinstance(payload, Mapping) else {}
    headers = _extract_headers(payload_map)

    from_name, from_email, from_domain = parse_from_header(headers.get("from", ""))
    subject = headers.get("subject", "").strip()
    has_unsubscribe = "list-unsubscribe" in headers
    received_at = _parse_received_at(raw_message, headers)

    plain_parts, html_parts = _extract_mime_bodies(payload_map)
    if plain_parts:
        body_clean = normalize_plain_text("\n\n".join(plain_parts))
    elif html_parts:
        body_clean = sanitize_html_to_text("\n".join(html_parts))
    else:
        raw_snippet = str(raw_message.get("snippet") or "")
        body_clean = (
            sanitize_html_to_text(raw_snippet)
            if "<" in raw_snippet
            else normalize_plain_text(html.unescape(raw_snippet))
        )

    raw_snippet_fallback = str(raw_message.get("snippet") or "")
    snippet = build_snippet(
        body_clean,
        fallback_snippet=raw_snippet_fallback,
        max_chars=snippet_max_chars,
    )

    return ParsedGmailMessage(
        gmail_message_id=gmail_message_id,
        thread_id=thread_id,
        from_name=from_name,
        from_email=from_email,
        from_domain=from_domain,
        subject=subject,
        snippet=snippet,
        body_clean=body_clean,
        received_at=received_at,
        has_unsubscribe=has_unsubscribe,
        gmail_is_unread="UNREAD" in labels,
    )
