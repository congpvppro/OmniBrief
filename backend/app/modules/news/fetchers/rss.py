"""Lightweight HTTP RSS/Atom fetcher with XXE, SSRF, and HTML sanitization controls."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from xml.etree import ElementTree as ET

import defusedxml.ElementTree as SafeET
import httpx
from defusedxml.common import DefusedXmlException

from app.core.logging import log_event
from app.infrastructure.http_safety import (
    RETRYABLE_STATUS_CODES,
    HostResolver,
    UnsafeOutboundUrlError,
    safe_http_get,
    sleep_backoff,
)
from app.modules.news.domain import (
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
    extract_readable_text,
    sanitize_html_to_text,
)
from app.modules.news.ports import FetchedCandidate, SourceRecord

logger = logging.getLogger("omnibrief.news.rss")

_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_CONTENT_NS = "{http://purl.org/rss/1.0/modules/content/}"
_DC_NS = "{http://purl.org/dc/elements/1.1/}"
_USER_AGENT = "OmniBrief/0.1 (+https://omnibrief.local)"


class SourceFetchError(Exception):
    """Raised when an upstream Source fails after bounded transient retries."""


class RssSourceFetcher:
    """Fetch and normalize RSS 2.0 / Atom 1.0 entries via an injected `httpx.AsyncClient`."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        min_excerpt_chars: int = 240,
        max_content_chars: int = 20_000,
        host_resolver: HostResolver | None = None,
    ) -> None:
        self._client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._min_excerpt_chars = min_excerpt_chars
        self._max_content_chars = max_content_chars
        self._host_resolver = host_resolver

    async def fetch(
        self,
        source: SourceRecord,
        *,
        max_candidates: int,
    ) -> list[FetchedCandidate]:
        """Fetch an RSS/Atom Source, normalize candidates, and extract full text when short."""
        xml_text = await self._get_text_with_retries(source.url)
        try:
            root = SafeET.fromstring(xml_text)
        except (DefusedXmlException, ET.ParseError) as exc:
            log_event(
                logger,
                logging.WARNING,
                "rss_xml_rejected",
                source_id=str(source.id),
                error_type=type(exc).__name__,
            )
            return []

        now = datetime.now(UTC)
        raw_entries = self._extract_entries(root)[:max_candidates]
        candidates: list[FetchedCandidate] = []

        for title, raw_link, excerpt_html, published_at in raw_entries:
            try:
                canonical = canonicalize_url(raw_link)
            except ValueError:
                continue

            body_text = sanitize_html_to_text(excerpt_html, max_chars=self._max_content_chars)
            if len(body_text) < self._min_excerpt_chars:
                fetched_body = await self._try_fetch_article_text(canonical)
                if len(fetched_body) > len(body_text):
                    body_text = fetched_body

            final_text = body_text or title
            candidates.append(
                FetchedCandidate(
                    source_id=source.id,
                    source_type=source.source_type,
                    source_name=source.name,
                    canonical_url=canonical,
                    url_hash=compute_url_hash(canonical),
                    title=title,
                    raw_content=final_text,
                    simhash=compute_simhash(f"{title}\n{final_text[:2000]}"),
                    published_at=published_at,
                    fetched_at=now,
                )
            )
        return candidates

    async def _try_fetch_article_text(self, article_url: str) -> str:
        try:
            response = await safe_http_get(
                self._client,
                article_url,
                timeout_seconds=self._timeout_seconds,
                headers={"User-Agent": _USER_AGENT},
                host_resolver=self._host_resolver,
            )
            if response.status_code >= 400:
                return ""
            content_type = response.headers.get("content-type", "").lower()
            if content_type and "html" not in content_type and "text" not in content_type:
                return ""
            return extract_readable_text(response.text, max_chars=self._max_content_chars)
        except (httpx.HTTPError, UnsafeOutboundUrlError):
            return ""

    async def _get_text_with_retries(self, url: str) -> str:
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                response = await safe_http_get(
                    self._client,
                    url,
                    timeout_seconds=self._timeout_seconds,
                    headers={"User-Agent": _USER_AGENT},
                    host_resolver=self._host_resolver,
                )
                if response.status_code in RETRYABLE_STATUS_CODES and attempt < self._max_retries:
                    await sleep_backoff(attempt, response.headers.get("Retry-After"))
                    continue
                if response.status_code >= 400:
                    raise SourceFetchError(f"Upstream Source returned HTTP {response.status_code}.")
                return response.text
            except UnsafeOutboundUrlError as exc:
                raise SourceFetchError("Upstream Source URL failed outbound safety check.") from exc
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    await sleep_backoff(attempt, None)
                    continue
                raise SourceFetchError("Failed to fetch upstream Source.") from exc

        raise SourceFetchError("Failed to fetch upstream Source.") from last_exc

    def _extract_entries(self, root: ET.Element) -> list[tuple[str, str, str, datetime]]:
        items = root.findall(".//item")
        if items:
            return [parsed for item in items if (parsed := self._parse_rss_item(item)) is not None]

        atom_entries = root.findall(f".//{_ATOM_NS}entry")
        if not atom_entries:
            atom_entries = root.findall(".//entry")
        return [
            parsed
            for entry in atom_entries
            if (parsed := self._parse_atom_entry(entry)) is not None
        ]

    def _parse_rss_item(self, item: ET.Element) -> tuple[str, str, str, datetime] | None:
        title = _clean_child_text(item.find("title"))
        link = _clean_child_text(item.find("link"))
        if not title or not link:
            return None

        content_encoded = _clean_child_text(item.find(f"{_CONTENT_NS}encoded"))
        description = _clean_child_text(item.find("description"))
        excerpt_html = content_encoded or description

        raw_date = _clean_child_text(item.find("pubDate")) or _clean_child_text(
            item.find(f"{_DC_NS}date")
        )
        published_at = _parse_timestamp(raw_date)
        return title, link, excerpt_html, published_at

    def _parse_atom_entry(self, entry: ET.Element) -> tuple[str, str, str, datetime] | None:
        title = _clean_child_text(entry.find(f"{_ATOM_NS}title")) or _clean_child_text(
            entry.find("title")
        )
        link = self._extract_atom_link(entry)
        if not title or not link:
            return None

        content_el = entry.find(f"{_ATOM_NS}content")
        if content_el is None:
            content_el = entry.find("content")
        summary_el = entry.find(f"{_ATOM_NS}summary")
        if summary_el is None:
            summary_el = entry.find("summary")

        excerpt_html = _clean_child_text(content_el) or _clean_child_text(summary_el)
        raw_date = (
            _clean_child_text(entry.find(f"{_ATOM_NS}published"))
            or _clean_child_text(entry.find(f"{_ATOM_NS}updated"))
            or _clean_child_text(entry.find("published"))
            or _clean_child_text(entry.find("updated"))
        )
        return title, link, excerpt_html, _parse_timestamp(raw_date)

    def _extract_atom_link(self, entry: ET.Element) -> str:
        links = entry.findall(f"{_ATOM_NS}link") or entry.findall("link")
        for link_el in links:
            rel = link_el.attrib.get("rel", "alternate")
            href = (link_el.attrib.get("href") or "").strip()
            if rel == "alternate" and href:
                return href
        for link_el in links:
            href = (link_el.attrib.get("href") or "").strip()
            if href:
                return href
        return ""


def _clean_child_text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return "".join(element.itertext()).strip()


def _parse_timestamp(raw: str) -> datetime:
    if not raw:
        return datetime.now(UTC)
    try:
        parsed = parsedate_to_datetime(raw)
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except (TypeError, ValueError):
        pass
    try:
        normalized = raw.replace("Z", "+00:00") if raw.endswith("Z") else raw
        parsed_iso = datetime.fromisoformat(normalized)
        return (
            parsed_iso.replace(tzinfo=UTC)
            if parsed_iso.tzinfo is None
            else parsed_iso.astimezone(UTC)
        )
    except ValueError:
        return datetime.now(UTC)
