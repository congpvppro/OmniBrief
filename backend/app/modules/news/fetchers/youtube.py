"""YouTube channel Atom feed + transcript fetcher for AI videos."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Protocol
from xml.etree.ElementTree import Element, ParseError

import defusedxml.ElementTree as SafeET
import httpx

from app.core.logging import log_event
from app.infrastructure.http_safety import HostResolver
from app.modules.news.domain import (
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
    sanitize_article_body,
    sanitize_html_to_text,
)
from app.modules.news.fetchers.common import coerce_int, http_get_with_retries, parse_utc_timestamp
from app.modules.news.ports import FetchedCandidate, SourceRecord

logger = logging.getLogger("omnibrief.news.youtube")

_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_YT_NS = "{http://www.youtube.com/xml/schemas/2015}"
_MEDIA_NS = "{http://search.yahoo.com/mrss/}"


class TranscriptResult:
    """Extracted clean transcript text and detected language."""

    def __init__(self, *, text: str, language: str | None = None) -> None:
        self.text = text
        self.language = language


class TranscriptLoader(Protocol):
    """Port loading a plain-text transcript for a YouTube video ID."""

    async def fetch_transcript(self, video_id: str) -> TranscriptResult | None: ...


def _extract_transcript_sync(
    video_id: str,
    languages: tuple[str, ...],
) -> TranscriptResult | None:
    from youtube_transcript_api import YouTubeTranscriptApi
    from youtube_transcript_api._errors import TranscriptsDisabled, VideoUnavailable

    try:
        api = YouTubeTranscriptApi()
        if hasattr(api, "fetch"):
            fetched = api.fetch(video_id, languages=list(languages))
            snippets = [
                str(getattr(snippet, "text", "") or "").strip()
                for snippet in fetched
                if str(getattr(snippet, "text", "") or "").strip()
            ]
            lang = getattr(fetched, "language_code", None)
            joined = sanitize_article_body(" ".join(snippets), max_chars=20_000)
            if not joined:
                return None
            return TranscriptResult(text=joined, language=str(lang) if lang else None)
        raw_segments = YouTubeTranscriptApi.get_transcript(  # type: ignore[attr-defined]
            video_id,
            languages=list(languages),
        )
        snippets = [
            str(seg.get("text") or "").strip()
            for seg in raw_segments
            if isinstance(seg, dict) and str(seg.get("text") or "").strip()
        ]
        joined = sanitize_article_body(" ".join(snippets), max_chars=20_000)
        if not joined:
            return None
        default_lang = languages[0] if languages else "en"
        return TranscriptResult(text=joined, language=default_lang)
    except (TranscriptsDisabled, VideoUnavailable, Exception):
        return None


class YoutubeTranscriptApiLoader:
    """Async wrapper running `youtube-transcript-api` in a worker thread (`PY-06`)."""

    def __init__(
        self,
        *,
        languages: tuple[str, ...] = ("en", "vi"),
        timeout_seconds: float = 12.0,
        max_concurrency: int = 4,
    ) -> None:
        self._languages = languages
        self._timeout_seconds = timeout_seconds
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))

    async def fetch_transcript(self, video_id: str) -> TranscriptResult | None:
        async with self._semaphore:
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(_extract_transcript_sync, video_id, self._languages),
                    timeout=self._timeout_seconds,
                )
            except TimeoutError:
                return None


def _child_text(parent: Element, tag: str) -> str:
    node = parent.find(tag)
    if node is None or node.text is None:
        return ""
    return node.text.strip()


class YoutubeSourceFetcher:
    """Fetch recent videos from a YouTube channel Atom feed and enrich with transcripts."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        transcript_loader: TranscriptLoader | None = None,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        max_content_chars: int = 20_000,
        host_resolver: HostResolver | None = None,
    ) -> None:
        self._client = http_client
        self._transcript_loader = (
            transcript_loader if transcript_loader is not None else YoutubeTranscriptApiLoader()
        )
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._max_content_chars = max_content_chars
        self._host_resolver = host_resolver

    async def fetch(
        self,
        source: SourceRecord,
        *,
        max_candidates: int,
    ) -> list[FetchedCandidate]:
        """Parse channel Atom XML, fetch video transcripts concurrently, and sanitize text."""
        response = await http_get_with_retries(
            self._client,
            source.url,
            timeout_seconds=self._timeout_seconds,
            max_retries=self._max_retries,
            headers={"Accept": "application/atom+xml, application/xml, text/xml"},
            host_resolver=self._host_resolver,
        )
        try:
            root = SafeET.fromstring(response.text)
        except (ParseError, ValueError, Exception) as exc:
            log_event(
                logger,
                logging.WARNING,
                "youtube_feed_parse_rejected",
                source_id=str(source.id),
                error_type=type(exc).__name__,
            )
            return []

        channel_name = sanitize_html_to_text(
            _child_text(root, f"{_ATOM_NS}title") or source.name,
            max_chars=160,
        )
        entries = root.findall(f"{_ATOM_NS}entry")[:max_candidates]
        now = datetime.now(UTC)

        semaphore = asyncio.Semaphore(4)
        built = await asyncio.gather(
            *(
                self._build_candidate(
                    entry,
                    source=source,
                    channel_name=channel_name,
                    fetched_at=now,
                    semaphore=semaphore,
                )
                for entry in entries
            )
        )
        return [item for item in built if item is not None]

    async def _build_candidate(
        self,
        entry: Element,
        *,
        source: SourceRecord,
        channel_name: str,
        fetched_at: datetime,
        semaphore: asyncio.Semaphore,
    ) -> FetchedCandidate | None:
        video_id = _child_text(entry, f"{_YT_NS}videoId")
        title = sanitize_html_to_text(_child_text(entry, f"{_ATOM_NS}title"), max_chars=400)
        if not title:
            return None

        raw_link = ""
        for link_el in entry.findall(f"{_ATOM_NS}link"):
            href = (link_el.attrib.get("href") or "").strip()
            if href:
                raw_link = href
                if link_el.attrib.get("rel", "alternate") == "alternate":
                    break
        if not raw_link and video_id:
            raw_link = f"https://www.youtube.com/watch?v={video_id}"
        if not raw_link:
            return None

        try:
            canonical = canonicalize_url(raw_link)
        except ValueError:
            return None

        media_group = entry.find(f"{_MEDIA_NS}group")
        description = ""
        views = 0
        if media_group is not None:
            description = sanitize_article_body(
                _child_text(media_group, f"{_MEDIA_NS}description"),
                max_chars=6_000,
            )
            community = media_group.find(f"{_MEDIA_NS}community")
            if community is not None:
                stats = community.find(f"{_MEDIA_NS}statistics")
                if stats is not None:
                    views = coerce_int(stats.attrib.get("views"), default=0)

        transcript: TranscriptResult | None = None
        if video_id:
            async with semaphore:
                transcript = await self._transcript_loader.fetch_transcript(video_id)

        body_parts: list[str] = []
        if transcript is not None and transcript.text:
            body_parts.append(transcript.text)
        if description:
            body_parts.append(f"Video description:\n{description}")
        final_body = "\n\n".join(body_parts)[: self._max_content_chars] or title

        raw_published = _child_text(entry, f"{_ATOM_NS}published") or _child_text(
            entry, f"{_ATOM_NS}updated"
        )
        published_at = parse_utc_timestamp(raw_published or None)

        metadata: dict[str, object] = {
            "channel_name": channel_name,
            "has_transcript": bool(transcript is not None and transcript.text),
        }
        if video_id:
            metadata["video_id"] = video_id
        if views > 0:
            metadata["views"] = views
        if transcript is not None and transcript.language:
            metadata["transcript_language"] = transcript.language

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
