"""Hybrid Reddit fetcher: lightweight JSON listing first, Playwright fallback on 403/429."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx

from app.core.logging import log_event
from app.infrastructure.browser.playwright_runner import BrowserPageFetcher
from app.infrastructure.http_safety import HostResolver, UnsafeOutboundUrlError, safe_http_get
from app.modules.news.domain import (
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
    extract_readable_text,
    sanitize_article_body,
    sanitize_html_to_text,
)
from app.modules.news.fetchers.common import (
    USER_AGENT,
    ScraperReauthRequiredError,
    SourceFetchError,
    coerce_int,
    http_get_with_retries,
    parse_utc_timestamp,
)
from app.modules.news.ports import FetchedCandidate, ScraperCredentialStore, SourceRecord

logger = logging.getLogger("omnibrief.news.reddit")

_REDDIT_LISTING_RE = re.compile(r"^/r/([A-Za-z0-9_]{2,32})(?:/(hot|new|top|rising))?")
_COUNT_RE = re.compile(r"([0-9][0-9,\.]*)")


def _extract_subreddit(source_url: str, fallback: str) -> str:
    parsed = urlsplit(source_url)
    match = _REDDIT_LISTING_RE.match(parsed.path)
    if match:
        return match.group(1)
    return fallback.removeprefix("r/").strip() or "reddit"


def _build_json_listing_url(source_url: str, *, limit: int) -> str:
    parts = urlsplit(source_url)
    params = dict(parse_qsl(parts.query, keep_blank_values=False))
    params["limit"] = str(limit)
    params["raw_json"] = "1"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), ""))


def _build_old_reddit_url(source_url: str) -> str:
    parts = urlsplit(source_url)
    match = _REDDIT_LISTING_RE.match(parts.path)
    if match:
        subreddit = match.group(1)
        listing = match.group(2) or "hot"
        return f"https://old.reddit.com/r/{subreddit}/{listing}/"
    cleaned_path = parts.path.removesuffix(".json")
    return f"https://old.reddit.com{cleaned_path}"


def _attrs_to_dict(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
    return {k: v for k, v in attrs if v is not None}


class _OldRedditListingParser(HTMLParser):
    """Parse post rows from `old.reddit.com` HTML listings."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.posts: list[dict[str, object]] = []
        self._current: dict[str, object] | None = None
        self._thing_depth = 0
        self._capture_target: str | None = None
        self._capture_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = _attrs_to_dict(attrs)
        classes = set((attr_map.get("class") or "").split())

        if tag == "div" and "thing" in classes and "promoted" not in classes:
            if self._current is not None:
                self.posts.append(self._current)
            self._current = {
                "stickied": "stickied" in classes,
                "permalink": attr_map.get("data-permalink") or "",
                "url": attr_map.get("data-url") or "",
                "author": attr_map.get("data-author") or "",
                "score": coerce_int(attr_map.get("data-score"), default=0),
                "comments": coerce_int(attr_map.get("data-comments-count"), default=0),
                "timestamp": attr_map.get("data-timestamp") or "",
                "title": "",
            }
            self._thing_depth = 1
            return

        if self._current is not None:
            if tag == "div":
                self._thing_depth += 1
            if tag == "a" and "title" in classes:
                self._capture_target = "title"
                self._capture_chunks = []
            elif tag == "a" and "comments" in classes:
                self._capture_target = "comments"
                self._capture_chunks = []
            elif tag == "time" and not self._current.get("timestamp"):
                dt_value = attr_map.get("datetime")
                if dt_value:
                    self._current["timestamp"] = dt_value

    def handle_endtag(self, tag: str) -> None:
        if self._current is None:
            return
        if tag == "a" and self._capture_target is not None:
            captured = "".join(self._capture_chunks).strip()
            if self._capture_target == "title" and captured:
                self._current["title"] = captured
            elif self._capture_target == "comments" and captured:
                match = _COUNT_RE.search(captured)
                if match and coerce_int(self._current.get("comments"), default=0) == 0:
                    self._current["comments"] = coerce_int(match.group(1), default=0)
            self._capture_target = None
            self._capture_chunks = []
        elif tag == "div":
            self._thing_depth -= 1
            if self._thing_depth <= 0:
                self.posts.append(self._current)
                self._current = None

    def handle_data(self, data: str) -> None:
        if self._capture_target is not None:
            self._capture_chunks.append(data)

    def close(self) -> None:
        super().close()
        if self._current is not None:
            self.posts.append(self._current)
            self._current = None


class RedditSourceFetcher:
    """Fetch subreddit listings via JSON API first, falling back to Playwright on 403/429."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        min_score: int = 50,
        min_comments: int = 10,
        max_content_chars: int = 20_000,
        host_resolver: HostResolver | None = None,
        browser_fetcher: BrowserPageFetcher | None = None,
        credential_store: ScraperCredentialStore | None = None,
    ) -> None:
        self._client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._min_score = min_score
        self._min_comments = min_comments
        self._max_content_chars = max_content_chars
        self._host_resolver = host_resolver
        self._browser_fetcher = browser_fetcher
        self._credential_store = credential_store

    async def fetch(
        self,
        source: SourceRecord,
        *,
        max_candidates: int,
    ) -> list[FetchedCandidate]:
        """Collect qualifying Reddit discussions via JSON API or Playwright fallback."""
        min_score = coerce_int(source.config_json.get("min_score"), default=self._min_score)
        min_comments = coerce_int(
            source.config_json.get("min_comments"), default=self._min_comments
        )
        subreddit = _extract_subreddit(source.url, source.name)

        try:
            return await self._fetch_via_http(
                source,
                subreddit=subreddit,
                min_score=min_score,
                min_comments=min_comments,
                max_candidates=max_candidates,
            )
        except SourceFetchError as exc:
            if exc.status_code not in {401, 403, 429} or self._browser_fetcher is None:
                raise
            log_event(
                logger,
                logging.INFO,
                "reddit_playwright_fallback_triggered",
                source_id=str(source.id),
                subreddit=subreddit,
                http_status=exc.status_code,
            )
            return await self._fetch_via_playwright(
                source,
                subreddit=subreddit,
                min_score=min_score,
                min_comments=min_comments,
                max_candidates=max_candidates,
            )

    async def _fetch_via_http(
        self,
        source: SourceRecord,
        *,
        subreddit: str,
        min_score: int,
        min_comments: int,
        max_candidates: int,
    ) -> list[FetchedCandidate]:
        fetch_limit = min(max(max_candidates * 2, max_candidates), 50)
        listing_url = _build_json_listing_url(source.url, limit=fetch_limit)
        response = await http_get_with_retries(
            self._client,
            listing_url,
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
                "reddit_json_decode_failed",
                source_id=str(source.id),
                error_type=type(exc).__name__,
            )
            if self._browser_fetcher is not None:
                return await self._fetch_via_playwright(
                    source,
                    subreddit=subreddit,
                    min_score=min_score,
                    min_comments=min_comments,
                    max_candidates=max_candidates,
                )
            return []

        if not isinstance(decoded, dict):
            return []
        data_node = decoded.get("data")
        if not isinstance(data_node, dict):
            return []
        children = data_node.get("children")
        if not isinstance(children, list):
            return []

        qualifying: list[dict[str, object]] = []
        for child in children:
            if not isinstance(child, dict):
                continue
            post = child.get("data")
            if not isinstance(post, dict):
                continue
            if post.get("stickied") is True or post.get("promoted") is True:
                continue
            score = coerce_int(post.get("score"), default=0)
            comments = coerce_int(post.get("num_comments"), default=0)
            if score < min_score and comments < min_comments:
                continue
            title = sanitize_html_to_text(str(post.get("title") or ""), max_chars=400)
            if not title:
                continue
            qualifying.append(post)
            if len(qualifying) >= max_candidates:
                break

        now = datetime.now(UTC)
        semaphore = asyncio.Semaphore(4)
        built = await asyncio.gather(
            *(
                self._build_http_candidate(
                    post,
                    source=source,
                    subreddit=subreddit,
                    fetched_at=now,
                    semaphore=semaphore,
                )
                for post in qualifying
            )
        )
        return [item for item in built if item is not None]

    async def _build_http_candidate(
        self,
        post: Mapping[str, object],
        *,
        source: SourceRecord,
        subreddit: str,
        fetched_at: datetime,
        semaphore: asyncio.Semaphore,
    ) -> FetchedCandidate | None:
        title = sanitize_html_to_text(str(post.get("title") or ""), max_chars=400)
        if not title:
            return None

        permalink = str(post.get("permalink") or "").strip()
        discussion_url = (
            f"https://www.reddit.com{permalink}"
            if permalink.startswith("/")
            else str(post.get("url") or source.url)
        )
        raw_external = str(post.get("url") or "").strip()
        is_self = bool(post.get("is_self")) or not raw_external
        target_url = discussion_url if is_self else raw_external
        try:
            canonical = canonicalize_url(target_url)
        except ValueError:
            canonical = canonicalize_url(discussion_url)

        selftext = sanitize_article_body(str(post.get("selftext") or ""), max_chars=12_000)
        external_text = ""
        if not is_self and "reddit.com" not in canonical and "redd.it" not in canonical:
            async with semaphore:
                external_text = await self._try_fetch_article_text(canonical)

        body_parts = [part for part in (selftext, external_text) if part]
        final_body = "\n\n".join(body_parts)[: self._max_content_chars] or title

        raw_created = post.get("created_utc") or post.get("created")
        published_at = parse_utc_timestamp(
            raw_created if isinstance(raw_created, str | int | float) else None
        )
        score = coerce_int(post.get("score"), default=0)
        comments = coerce_int(post.get("num_comments"), default=0)
        author = sanitize_html_to_text(str(post.get("author") or ""), max_chars=80)

        metadata: dict[str, object] = {
            "subreddit": str(post.get("subreddit") or subreddit),
            "score": score,
            "comments": comments,
            "discussion_url": discussion_url,
            "fetch_mode": "http_json",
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
            raw_content=final_body,
            simhash=compute_simhash(f"{title}\n{final_body[:2000]}"),
            published_at=published_at,
            fetched_at=fetched_at,
            metadata_json=metadata,
        )

    async def _fetch_via_playwright(
        self,
        source: SourceRecord,
        *,
        subreddit: str,
        min_score: int,
        min_comments: int,
        max_candidates: int,
    ) -> list[FetchedCandidate]:
        assert self._browser_fetcher is not None
        cookies: Sequence[Mapping[str, object]] = ()
        if self._credential_store is not None:
            cookies = await self._credential_store.load_cookies("reddit")

        old_url = _build_old_reddit_url(source.url)
        result = await self._browser_fetcher.fetch_page(
            old_url,
            cookies=cookies,
            wait_selector="div.thing",
            scroll_steps=1,
        )
        lowered_url = result.final_url.lower()
        lowered_text = result.text.lower()
        is_blocked = (
            result.status_code in {401, 403}
            or "/login" in lowered_url
            or "blocked by network security" in lowered_text
        )
        if is_blocked:
            if cookies and self._credential_store is not None:
                reason = "Reddit Playwright session cookies expired or were rejected."
                await self._credential_store.mark_reauth_required("reddit", reason=reason)
                raise ScraperReauthRequiredError(provider="reddit", reason=reason)
            raise SourceFetchError("Reddit blocked Playwright fallback access.")

        parser = _OldRedditListingParser()
        parser.feed(result.html)
        parser.close()

        if cookies and self._credential_store is not None and parser.posts:
            await self._credential_store.mark_verified("reddit")

        now = datetime.now(UTC)
        candidates: list[FetchedCandidate] = []
        for post in parser.posts:
            if post.get("stickied") is True:
                continue
            title = sanitize_html_to_text(str(post.get("title") or ""), max_chars=400)
            if not title:
                continue
            score = coerce_int(post.get("score"), default=0)
            comments = coerce_int(post.get("comments"), default=0)
            if score < min_score and comments < min_comments:
                continue

            permalink = str(post.get("permalink") or "").strip()
            discussion_url = (
                f"https://www.reddit.com{permalink}" if permalink.startswith("/") else old_url
            )
            raw_url = str(post.get("url") or "").strip()
            target_url = raw_url if raw_url.startswith(("http://", "https://")) else discussion_url
            try:
                canonical = canonicalize_url(target_url)
            except ValueError:
                canonical = canonicalize_url(discussion_url)

            raw_ts = post.get("timestamp")
            published_at = parse_utc_timestamp(
                raw_ts if isinstance(raw_ts, str | int | float) else None
            )
            if raw_ts and str(raw_ts).isdigit() and len(str(raw_ts)) >= 13:
                published_at = parse_utc_timestamp(int(str(raw_ts)) / 1000.0)

            author = sanitize_html_to_text(str(post.get("author") or ""), max_chars=80)
            metadata: dict[str, object] = {
                "subreddit": subreddit,
                "score": score,
                "comments": comments,
                "discussion_url": discussion_url,
                "fetch_mode": "playwright",
            }
            if author:
                metadata["author"] = author

            candidates.append(
                FetchedCandidate(
                    source_id=source.id,
                    source_type=source.source_type,
                    source_name=source.name,
                    canonical_url=canonical,
                    url_hash=compute_url_hash(canonical),
                    title=title,
                    raw_content=title,
                    simhash=compute_simhash(title),
                    published_at=published_at,
                    fetched_at=now,
                    metadata_json=metadata,
                )
            )
            if len(candidates) >= max_candidates:
                break
        return candidates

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
