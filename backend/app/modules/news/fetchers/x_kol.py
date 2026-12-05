"""Playwright cookie-authenticated fetcher for X (Twitter) AI Builder KOL timelines."""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import urlparse

from app.core.logging import log_event
from app.infrastructure.browser.playwright_runner import BrowserPageFetcher
from app.modules.news.domain import (
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
    sanitize_article_body,
    sanitize_html_to_text,
)
from app.modules.news.fetchers.common import (
    ScraperReauthRequiredError,
    SourceFetchError,
    coerce_int,
    parse_utc_timestamp,
)
from app.modules.news.ports import FetchedCandidate, ScraperCredentialStore, SourceRecord

logger = logging.getLogger("omnibrief.news.x_kol")

_TWEET_STATUS_RE = re.compile(r"^/([A-Za-z0-9_]{1,15})/status/(\d+)")
_ENGAGEMENT_COUNT_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)\s*([kKmM])?")
_IGNORED_TWEET_TAGS = frozenset(
    {"script", "style", "iframe", "noscript", "svg", "object", "embed", "template"}
)


def _parse_metric_count(raw: str) -> int:
    text = raw.strip()
    if not text:
        return 0
    match = _ENGAGEMENT_COUNT_RE.search(text.replace(",", ""))
    if not match:
        return 0
    number = float(match.group(1))
    suffix = (match.group(2) or "").lower()
    if suffix == "k":
        number *= 1_000
    elif suffix == "m":
        number *= 1_000_000
    return int(number)


def _extract_profile_handle(source_url: str) -> str:
    parsed = urlparse(source_url)
    segments = [seg for seg in parsed.path.split("/") if seg]
    return segments[0] if segments else "x"


def _attrs_to_dict(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
    return {k: v for k, v in attrs if v is not None}


class _XTweetHtmlParser(HTMLParser):
    """Extract tweet permalinks, timestamps, and metrics from tweet article markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tweets: list[dict[str, object]] = []
        self._current: dict[str, object] | None = None
        self._article_depth = 0
        self._in_tweet_text = False
        self._tweet_text_depth = 0
        self._tweet_text_chunks: list[str] = []
        self._metric_target: str | None = None
        self._metric_chunks: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        if lowered in _IGNORED_TWEET_TAGS:
            self._ignored_depth += 1
            return
        if self._ignored_depth > 0:
            return
        attr_map = _attrs_to_dict(attrs)
        testid = attr_map.get("data-testid")

        if tag == "article" and testid == "tweet":
            if self._current is None:
                self._current = {
                    "tweet_id": "",
                    "handle": "",
                    "permalink": "",
                    "timestamp": "",
                    "text": "",
                    "likes": 0,
                    "reposts": 0,
                    "replies": 0,
                }
                self._article_depth = 1
                return

        if self._current is None:
            return

        if tag == "article":
            self._article_depth += 1

        if tag == "div" and testid == "tweetText":
            self._in_tweet_text = True
            self._tweet_text_depth = 1
            return

        if self._in_tweet_text and tag == "div":
            self._tweet_text_depth += 1

        if tag == "a":
            href = attr_map.get("href") or ""
            match = _TWEET_STATUS_RE.match(href)
            if match and not self._current["tweet_id"]:
                self._current["handle"] = match.group(1)
                self._current["tweet_id"] = match.group(2)
                self._current["permalink"] = (
                    f"https://x.com/{match.group(1)}/status/{match.group(2)}"
                )

        if tag == "time" and not self._current["timestamp"]:
            dt = attr_map.get("datetime")
            if dt:
                self._current["timestamp"] = dt

        if tag in {"button", "div"} and testid in {"like", "retweet", "reply"}:
            metric_key = {
                "like": "likes",
                "retweet": "reposts",
                "reply": "replies",
            }[testid]
            aria_label = attr_map.get("aria-label") or ""
            parsed_aria = _parse_metric_count(aria_label)
            if parsed_aria > 0:
                self._current[metric_key] = parsed_aria
            self._metric_target = metric_key
            self._metric_chunks = []

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered in _IGNORED_TWEET_TAGS:
            if self._ignored_depth > 0:
                self._ignored_depth -= 1
            return
        if self._ignored_depth > 0:
            return
        if self._current is None:
            return

        if self._in_tweet_text and tag == "div":
            self._tweet_text_depth -= 1
            if self._tweet_text_depth <= 0:
                self._in_tweet_text = False

        if tag in {"button", "div"} and self._metric_target is not None:
            metric_text = "".join(self._metric_chunks).strip()
            if coerce_int(self._current[self._metric_target], default=0) == 0 and metric_text:
                self._current[self._metric_target] = _parse_metric_count(metric_text)
            self._metric_target = None
            self._metric_chunks = []

        if tag == "article":
            self._article_depth -= 1
            if self._article_depth <= 0:
                self._current["text"] = " ".join(self._tweet_text_chunks).strip()
                if self._current["tweet_id"] or self._current["text"]:
                    self.tweets.append(self._current)
                self._current = None
                self._tweet_text_chunks = []

    def handle_data(self, data: str) -> None:
        if self._current is None or self._ignored_depth > 0:
            return
        if self._in_tweet_text:
            self._tweet_text_chunks.append(data)
        if self._metric_target is not None:
            self._metric_chunks.append(data)

    def close(self) -> None:
        super().close()
        if self._current is not None:
            self._current["text"] = " ".join(self._tweet_text_chunks).strip()
            if self._current["tweet_id"] or self._current["text"]:
                self.tweets.append(self._current)
            self._current = None
            self._tweet_text_chunks = []


class XKolSourceFetcher:
    """Scrape X (Twitter) KOL timelines via Playwright with encrypted cookies (`ING-04`)."""

    def __init__(
        self,
        *,
        browser_fetcher: BrowserPageFetcher | None,
        credential_store: ScraperCredentialStore | None,
        min_likes: int = 25,
        min_reposts: int = 5,
        max_content_chars: int = 8_000,
    ) -> None:
        self._browser_fetcher = browser_fetcher
        self._credential_store = credential_store
        self._min_likes = min_likes
        self._min_reposts = min_reposts
        self._max_content_chars = max_content_chars

    async def fetch(
        self,
        source: SourceRecord,
        *,
        max_candidates: int,
    ) -> list[FetchedCandidate]:
        """Load X cookies, render profile timeline, detect auth walls, and extract tweets."""
        if self._browser_fetcher is None:
            raise SourceFetchError(
                "Playwright browser scraping is disabled for X Builders sources."
            )
        if self._credential_store is None:
            raise ScraperReauthRequiredError(
                provider="x",
                reason="X session cookies (auth_token and ct0) must be configured in Scraper Auth.",
            )

        cookies = await self._credential_store.load_cookies("x")
        if not cookies:
            raise ScraperReauthRequiredError(
                provider="x",
                reason="X session cookies (auth_token and ct0) must be configured in Scraper Auth.",
            )

        result = await self._browser_fetcher.fetch_page(
            source.url,
            cookies=cookies,
            wait_selector='article[data-testid="tweet"]',
            scroll_steps=2,
        )

        parser = _XTweetHtmlParser()
        parser.feed(result.html)
        parser.close()

        lowered_final = result.final_url.lower()
        lowered_text = result.text.lower()
        is_auth_wall = (
            result.status_code in {401, 403}
            or "/login" in lowered_final
            or "/i/flow/login" in lowered_final
            or (
                len(parser.tweets) == 0
                and ("sign in to x" in lowered_text or "log in to x" in lowered_text)
            )
        )
        if is_auth_wall:
            reason = (
                "X session expired or login wall encountered; please re-enter auth_token and ct0."
            )
            await self._credential_store.mark_reauth_required("x", reason=reason)
            log_event(logger, logging.WARNING, "x_kol_reauth_required", source_id=str(source.id))
            raise ScraperReauthRequiredError(provider="x", reason=reason)

        await self._credential_store.mark_verified("x")

        min_likes = coerce_int(source.config_json.get("min_likes"), default=self._min_likes)
        min_reposts = coerce_int(source.config_json.get("min_reposts"), default=self._min_reposts)
        profile_handle = _extract_profile_handle(source.url)
        now = datetime.now(UTC)

        candidates: list[FetchedCandidate] = []
        for tweet in parser.tweets:
            body_text = sanitize_article_body(
                str(tweet.get("text") or ""),
                max_chars=self._max_content_chars,
            )
            if not body_text:
                continue

            likes = coerce_int(tweet.get("likes"), default=0)
            reposts = coerce_int(tweet.get("reposts"), default=0)
            replies = coerce_int(tweet.get("replies"), default=0)
            if likes < min_likes and reposts < min_reposts:
                continue

            handle = str(tweet.get("handle") or profile_handle)
            tweet_id = str(tweet.get("tweet_id") or "")
            raw_permalink = str(tweet.get("permalink") or "")
            target_url = (
                raw_permalink
                if raw_permalink
                else f"https://x.com/{profile_handle}?fallback={compute_url_hash(body_text)[:12]}"
            )
            canonical = canonicalize_url(target_url)

            headline = sanitize_html_to_text(body_text.replace("\n", " "), max_chars=140)
            title = f"@{handle}: {headline}"
            raw_ts = tweet.get("timestamp")
            published_at = parse_utc_timestamp(str(raw_ts) if raw_ts else None)

            metadata: dict[str, object] = {
                "handle": handle,
                "likes": likes,
                "reposts": reposts,
                "replies": replies,
            }
            if tweet_id:
                metadata["tweet_id"] = tweet_id

            candidates.append(
                FetchedCandidate(
                    source_id=source.id,
                    source_type=source.source_type,
                    source_name=source.name,
                    canonical_url=canonical,
                    url_hash=compute_url_hash(canonical),
                    title=title,
                    raw_content=body_text,
                    simhash=compute_simhash(body_text),
                    published_at=published_at,
                    fetched_at=now,
                    metadata_json=metadata,
                )
            )
            if len(candidates) >= max_candidates:
                break

        return candidates
