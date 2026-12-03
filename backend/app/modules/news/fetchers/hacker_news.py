"""Lightweight HTTP/API fetcher for Hacker News with engagement gates and comment context."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from app.core.logging import log_event
from app.infrastructure.http_safety import HostResolver, UnsafeOutboundUrlError, safe_http_get
from app.modules.news.domain import (
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
    extract_readable_text,
    sanitize_html_to_text,
)
from app.modules.news.fetchers.common import (
    USER_AGENT,
    coerce_int,
    http_get_with_retries,
    parse_utc_timestamp,
)
from app.modules.news.ports import FetchedCandidate, SourceRecord

logger = logging.getLogger("omnibrief.news.hacker_news")

_MAX_INSPECTED_IDS = 80
_MAX_TOP_COMMENTS = 3


class HackerNewsSourceFetcher:
    """Fetch front-page Hacker News stories passing points/comments engagement gates."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        min_points: int = 50,
        min_comments: int = 15,
        max_content_chars: int = 20_000,
        host_resolver: HostResolver | None = None,
    ) -> None:
        self._client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._min_points = min_points
        self._min_comments = min_comments
        self._max_content_chars = max_content_chars
        self._host_resolver = host_resolver

    async def fetch(
        self,
        source: SourceRecord,
        *,
        max_candidates: int,
    ) -> list[FetchedCandidate]:
        """Fetch HN top stories, enforce engagement gates pre-LLM, and extract context."""
        response = await http_get_with_retries(
            self._client,
            source.url,
            timeout_seconds=self._timeout_seconds,
            max_retries=self._max_retries,
            headers={"Accept": "application/json"},
            host_resolver=self._host_resolver,
        )
        try:
            decoded: object = response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            log_event(
                logger,
                logging.WARNING,
                "hacker_news_ids_rejected",
                source_id=str(source.id),
                error_type=type(exc).__name__,
            )
            return []

        if not isinstance(decoded, list):
            return []

        inspect_limit = min(max(max_candidates * 4, max_candidates), _MAX_INSPECTED_IDS)
        story_ids = [
            coerce_int(raw_id, default=0)
            for raw_id in decoded[:inspect_limit]
            if raw_id is not None
        ]
        story_ids = [item_id for item_id in story_ids if item_id > 0]
        if not story_ids:
            return []

        api_base = _derive_hn_api_base(source.url)
        min_points = coerce_int(source.config_json.get("min_points"), default=self._min_points)
        min_comments = coerce_int(
            source.config_json.get("min_comments"), default=self._min_comments
        )

        semaphore = asyncio.Semaphore(8)
        raw_items = await asyncio.gather(
            *(self._fetch_item(api_base, item_id, semaphore) for item_id in story_ids)
        )

        qualifying: list[dict[str, object]] = []
        for item in raw_items:
            if item is None or item.get("type") != "story":
                continue
            if item.get("deleted") is True or item.get("dead") is True:
                continue
            title = sanitize_html_to_text(str(item.get("title") or ""), max_chars=400)
            if not title:
                continue
            points = coerce_int(item.get("score"), default=0)
            comments = coerce_int(item.get("descendants"), default=0)
            if points < min_points and comments < min_comments:
                continue
            qualifying.append(item)
            if len(qualifying) >= max_candidates:
                break

        now = datetime.now(UTC)
        candidates = await asyncio.gather(
            *(
                self._build_candidate(
                    item,
                    source=source,
                    api_base=api_base,
                    semaphore=semaphore,
                    fetched_at=now,
                )
                for item in qualifying
            )
        )
        return [cand for cand in candidates if cand is not None]

    async def _fetch_item(
        self,
        api_base: str,
        item_id: int,
        semaphore: asyncio.Semaphore,
    ) -> dict[str, object] | None:
        item_url = f"{api_base}/v0/item/{item_id}.json"
        async with semaphore:
            try:
                response = await http_get_with_retries(
                    self._client,
                    item_url,
                    timeout_seconds=self._timeout_seconds,
                    max_retries=1,
                    headers={"Accept": "application/json"},
                    host_resolver=self._host_resolver,
                )
                decoded: object = response.json()
            except Exception:
                return None
        return decoded if isinstance(decoded, dict) else None

    async def _build_candidate(
        self,
        item: dict[str, object],
        *,
        source: SourceRecord,
        api_base: str,
        semaphore: asyncio.Semaphore,
        fetched_at: datetime,
    ) -> FetchedCandidate | None:
        story_id = coerce_int(item.get("id"), default=0)
        if story_id <= 0:
            return None

        title = sanitize_html_to_text(str(item.get("title") or ""), max_chars=400)
        if not title:
            return None

        discussion_url = f"https://news.ycombinator.com/item?id={story_id}"
        external_url = str(item.get("url") or "").strip()
        target_url = external_url if external_url else discussion_url
        try:
            canonical = canonicalize_url(target_url)
        except ValueError:
            canonical = discussion_url

        story_text = sanitize_html_to_text(str(item.get("text") or ""), max_chars=6000)

        kid_ids: list[int] = []
        raw_kids = item.get("kids")
        if isinstance(raw_kids, list):
            for raw_kid in raw_kids[:_MAX_TOP_COMMENTS]:
                kid_id = coerce_int(raw_kid, default=0)
                if kid_id > 0:
                    kid_ids.append(kid_id)

        article_text_task = (
            self._try_fetch_article_text(canonical) if external_url else _noop_empty_text()
        )
        comment_tasks = asyncio.gather(
            *(self._fetch_item(api_base, kid_id, semaphore) for kid_id in kid_ids)
        )
        article_text, comment_items = await asyncio.gather(article_text_task, comment_tasks)

        comment_lines: list[str] = []
        for comment_obj in comment_items:
            if not isinstance(comment_obj, dict):
                continue
            if comment_obj.get("deleted") is True or comment_obj.get("dead") is True:
                continue
            cleaned_comment = sanitize_html_to_text(
                str(comment_obj.get("text") or ""), max_chars=800
            )
            if cleaned_comment:
                author = sanitize_html_to_text(str(comment_obj.get("by") or "anon"), max_chars=60)
                comment_lines.append(f"- {author}: {cleaned_comment}")

        body_parts: list[str] = []
        if story_text:
            body_parts.append(story_text)
        if article_text:
            body_parts.append(article_text)
        if comment_lines:
            body_parts.append("Top HN discussion:\n" + "\n".join(comment_lines))

        final_text = "\n\n".join(body_parts)[: self._max_content_chars] or title
        points = coerce_int(item.get("score"), default=0)
        comments = coerce_int(item.get("descendants"), default=0)
        author = sanitize_html_to_text(str(item.get("by") or ""), max_chars=80)
        raw_time = item.get("time")
        published_at = parse_utc_timestamp(
            raw_time if isinstance(raw_time, str | int | float) else None
        )

        metadata: dict[str, object] = {
            "points": points,
            "comments": comments,
            "discussion_url": discussion_url,
            "hn_item_id": story_id,
        }
        if author:
            metadata["author"] = author

        return FetchedCandidate(
            source_id=source.id,
            source_type=source.source_type,
            source_name=source.name,
            canonical_url=canonical,
            url_hash=compute_url_hash(canonical),
            title=title,
            raw_content=final_text,
            simhash=compute_simhash(f"{title}\n{final_text[:2000]}"),
            published_at=published_at,
            fetched_at=fetched_at,
            metadata_json=metadata,
        )

    async def _try_fetch_article_text(self, article_url: str) -> str:
        try:
            response = await safe_http_get(
                self._client,
                article_url,
                timeout_seconds=self._timeout_seconds,
                headers={"User-Agent": USER_AGENT},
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


async def _noop_empty_text() -> str:
    return ""


def _derive_hn_api_base(source_url: str) -> str:
    parsed = urlparse(source_url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return "https://hacker-news.firebaseio.com"
