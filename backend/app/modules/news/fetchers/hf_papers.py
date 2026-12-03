"""Lightweight HTTP/API fetcher for Hugging Face Daily Papers."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

import httpx

from app.core.logging import log_event
from app.infrastructure.http_safety import HostResolver
from app.modules.news.domain import (
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
    sanitize_html_to_text,
)
from app.modules.news.fetchers.common import coerce_int, http_get_with_retries, parse_utc_timestamp
from app.modules.news.ports import FetchedCandidate, SourceRecord

logger = logging.getLogger("omnibrief.news.hf_papers")


class HfPapersSourceFetcher:
    """Fetch top community-ranked papers from Hugging Face Daily Papers API."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        min_upvotes: int = 5,
        max_content_chars: int = 20_000,
        host_resolver: HostResolver | None = None,
    ) -> None:
        self._client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._min_upvotes = min_upvotes
        self._max_content_chars = max_content_chars
        self._host_resolver = host_resolver

    async def fetch(
        self,
        source: SourceRecord,
        *,
        max_candidates: int,
    ) -> list[FetchedCandidate]:
        """Fetch HF Daily Papers JSON, apply upvotes gate, sanitize abstract, and cap."""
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
                "hf_papers_json_rejected",
                source_id=str(source.id),
                error_type=type(exc).__name__,
            )
            return []

        raw_items: list[object]
        if isinstance(decoded, list):
            raw_items = decoded
        elif isinstance(decoded, dict) and isinstance(decoded.get("papers"), list):
            raw_items = decoded["papers"]
        else:
            return []

        effective_min_upvotes = coerce_int(
            source.config_json.get("min_upvotes"),
            default=self._min_upvotes,
        )
        now = datetime.now(UTC)
        parsed_entries: list[tuple[int, FetchedCandidate]] = []

        for entry in raw_items:
            if not isinstance(entry, dict):
                continue
            candidate = self._parse_entry(
                entry,
                source=source,
                min_upvotes=effective_min_upvotes,
                fetched_at=now,
            )
            if candidate is not None:
                upvotes = coerce_int(candidate.metadata_json.get("upvotes"), default=0)
                parsed_entries.append((upvotes, candidate))

        parsed_entries.sort(key=lambda pair: pair[0], reverse=True)
        return [candidate for _, candidate in parsed_entries[:max_candidates]]

    def _parse_entry(
        self,
        entry: dict[str, object],
        *,
        source: SourceRecord,
        min_upvotes: int,
        fetched_at: datetime,
    ) -> FetchedCandidate | None:
        paper_obj = entry.get("paper")
        paper = paper_obj if isinstance(paper_obj, dict) else entry

        paper_id = str(paper.get("id") or entry.get("id") or "").strip()
        raw_title = str(paper.get("title") or entry.get("title") or "").strip()
        title = sanitize_html_to_text(raw_title, max_chars=400)
        if not title:
            return None

        upvotes = coerce_int(paper.get("upvotes") or entry.get("upvotes"), default=0)
        if upvotes < min_upvotes:
            return None

        comments = coerce_int(entry.get("numComments") or paper.get("numComments"), default=0)
        raw_url = str(paper.get("url") or entry.get("url") or "").strip()
        if not raw_url and paper_id:
            raw_url = f"https://huggingface.co/papers/{paper_id}"
        if not raw_url:
            return None

        try:
            canonical = canonicalize_url(raw_url)
        except ValueError:
            return None

        raw_summary = str(paper.get("summary") or entry.get("summary") or "").strip()
        clean_summary = sanitize_html_to_text(raw_summary, max_chars=self._max_content_chars)
        authors = _extract_authors(paper.get("authors"))
        arxiv_url = f"https://arxiv.org/abs/{paper_id}" if paper_id else None

        body_parts: list[str] = []
        if clean_summary:
            body_parts.append(clean_summary)
        if authors:
            body_parts.append(f"Authors: {', '.join(authors)}")
        if arxiv_url:
            body_parts.append(f"arXiv: {arxiv_url}")
        body_parts.append(f"Community upvotes: {upvotes} · Comments: {comments}")
        final_text = "\n\n".join(body_parts)[: self._max_content_chars]

        published_raw = paper.get("publishedAt") or entry.get("publishedAt")
        published_at = parse_utc_timestamp(
            published_raw if isinstance(published_raw, str | int | float) else None
        )

        metadata: dict[str, object] = {
            "upvotes": upvotes,
            "comments": comments,
            "discussion_url": canonical,
        }
        if paper_id:
            metadata["paper_id"] = paper_id
        if arxiv_url:
            metadata["arxiv_url"] = arxiv_url
        if authors:
            metadata["authors"] = authors

        return FetchedCandidate(
            source_id=source.id,
            source_type=source.source_type,
            source_name=source.name,
            canonical_url=canonical,
            url_hash=compute_url_hash(canonical),
            title=title,
            raw_content=final_text or title,
            simhash=compute_simhash(f"{title}\n{final_text[:2000]}"),
            published_at=published_at,
            fetched_at=fetched_at,
            metadata_json=metadata,
        )


def _extract_authors(raw_authors: object) -> list[str]:
    if not isinstance(raw_authors, list):
        return []
    names: list[str] = []
    for item in raw_authors[:8]:
        if isinstance(item, dict):
            name = sanitize_html_to_text(str(item.get("name") or ""), max_chars=100)
        elif isinstance(item, str):
            name = sanitize_html_to_text(item, max_chars=100)
        else:
            continue
        if name:
            names.append(name)
    return names
