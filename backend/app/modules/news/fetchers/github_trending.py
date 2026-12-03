"""Lightweight HTTP fetcher for GitHub Trending repositories with README extraction."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser

import httpx

from app.infrastructure.http_safety import HostResolver, UnsafeOutboundUrlError, safe_http_get
from app.modules.news.domain import (
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
    sanitize_article_body,
    sanitize_html_to_text,
)
from app.modules.news.fetchers.common import USER_AGENT, coerce_int, http_get_with_retries
from app.modules.news.ports import FetchedCandidate, SourceRecord

logger = logging.getLogger("omnibrief.news.github_trending")

_STARS_TODAY_RE = re.compile(r"([\d,]+)\s+stars\s+today", re.IGNORECASE)
_REPO_HREF_RE = re.compile(r"^/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$")


@dataclass
class _TrendingRepoEntry:
    repo_full_name: str
    url: str
    description: str
    language: str | None
    stars: int
    forks: int
    stars_today: int


class _GithubTrendingHtmlParser(HTMLParser):
    """Parse `<article class='Box-row'>` repository entries from GitHub Trending HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.entries: list[_TrendingRepoEntry] = []
        self._in_article = False
        self._article_depth = 0
        self._in_h2 = False
        self._in_repo_link = False
        self._in_description = False
        self._in_language = False
        self._in_stars_link = False
        self._in_forks_link = False
        self._in_stars_today_span = False

        self._repo_href = ""
        self._repo_chunks: list[str] = []
        self._desc_chunks: list[str] = []
        self._lang_chunks: list[str] = []
        self._stars_chunks: list[str] = []
        self._forks_chunks: list[str] = []
        self._stars_today_chunks: list[str] = []

    def _reset_current(self) -> None:
        self._in_h2 = False
        self._in_repo_link = False
        self._in_description = False
        self._in_language = False
        self._in_stars_link = False
        self._in_forks_link = False
        self._in_stars_today_span = False
        self._repo_href = ""
        self._repo_chunks = []
        self._desc_chunks = []
        self._lang_chunks = []
        self._stars_chunks = []
        self._forks_chunks = []
        self._stars_today_chunks = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        classes = set(attr_map.get("class", "").split())
        lowered = tag.lower()

        if lowered == "article" and "Box-row" in classes:
            self._in_article = True
            self._article_depth = 1
            self._reset_current()
            return

        if not self._in_article:
            return

        if lowered == "article":
            self._article_depth += 1

        if lowered == "h2":
            self._in_h2 = True
        elif lowered == "a":
            href = attr_map.get("href", "").strip()
            if self._in_h2 and _REPO_HREF_RE.match(href):
                self._in_repo_link = True
                self._repo_href = href
            elif href.endswith("/stargazers"):
                self._in_stars_link = True
            elif href.endswith("/forks"):
                self._in_forks_link = True
        elif lowered == "p" and not self._desc_chunks:
            self._in_description = True
        elif lowered == "span":
            if attr_map.get("itemprop") == "programmingLanguage":
                self._in_language = True
            elif "float-sm-right" in classes:
                self._in_stars_today_span = True

    def handle_endtag(self, tag: str) -> None:
        if not self._in_article:
            return
        lowered = tag.lower()
        if lowered == "article":
            self._article_depth -= 1
            if self._article_depth <= 0:
                self._finalize_entry()
                self._in_article = False
            return

        if lowered == "h2":
            self._in_h2 = False
            self._in_repo_link = False
        elif lowered == "a":
            self._in_repo_link = False
            self._in_stars_link = False
            self._in_forks_link = False
        elif lowered == "p":
            self._in_description = False
        elif lowered == "span":
            self._in_language = False
            self._in_stars_today_span = False

    def handle_data(self, data: str) -> None:
        if not self._in_article:
            return
        if self._in_repo_link:
            self._repo_chunks.append(data)
        elif self._in_description:
            self._desc_chunks.append(data)
        elif self._in_language:
            self._lang_chunks.append(data)
        elif self._in_stars_link:
            self._stars_chunks.append(data)
        elif self._in_forks_link:
            self._forks_chunks.append(data)
        elif self._in_stars_today_span:
            self._stars_today_chunks.append(data)

    def _finalize_entry(self) -> None:
        match = _REPO_HREF_RE.match(self._repo_href)
        if match is None:
            return
        repo_full_name = match.group(1)
        description = " ".join("".join(self._desc_chunks).split())
        language_raw = " ".join("".join(self._lang_chunks).split())
        language = language_raw or None
        stars = coerce_int("".join(self._stars_chunks), default=0)
        forks = coerce_int("".join(self._forks_chunks), default=0)

        stars_today = 0
        today_text = "".join(self._stars_today_chunks)
        today_match = _STARS_TODAY_RE.search(today_text)
        if today_match:
            stars_today = coerce_int(today_match.group(1), default=0)

        self.entries.append(
            _TrendingRepoEntry(
                repo_full_name=repo_full_name,
                url=f"https://github.com/{repo_full_name}",
                description=description,
                language=language,
                stars=stars,
                forks=forks,
                stars_today=stars_today,
            )
        )


class GithubTrendingSourceFetcher:
    """Fetch trending GitHub repositories, parse metadata, and extract sanitized README text."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        min_stars: int = 0,
        max_content_chars: int = 20_000,
        host_resolver: HostResolver | None = None,
    ) -> None:
        self._client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._min_stars = min_stars
        self._max_content_chars = max_content_chars
        self._host_resolver = host_resolver

    async def fetch(
        self,
        source: SourceRecord,
        *,
        max_candidates: int,
    ) -> list[FetchedCandidate]:
        """Fetch GitHub Trending HTML, filter by min_stars, extract README, and cap."""
        response = await http_get_with_retries(
            self._client,
            source.url,
            timeout_seconds=self._timeout_seconds,
            max_retries=self._max_retries,
            headers={"Accept": "text/html"},
            host_resolver=self._host_resolver,
        )

        parser = _GithubTrendingHtmlParser()
        parser.feed(response.text)
        parser.close()

        effective_min_stars = coerce_int(
            source.config_json.get("min_stars"), default=self._min_stars
        )
        qualifying = [entry for entry in parser.entries if entry.stars >= effective_min_stars][
            :max_candidates
        ]
        if not qualifying:
            return []

        now = datetime.now(UTC)
        semaphore = asyncio.Semaphore(5)
        candidates = await asyncio.gather(
            *(
                self._build_candidate(
                    entry,
                    source=source,
                    semaphore=semaphore,
                    fetched_at=now,
                )
                for entry in qualifying
            )
        )
        return [cand for cand in candidates if cand is not None]

    async def _build_candidate(
        self,
        entry: _TrendingRepoEntry,
        *,
        source: SourceRecord,
        semaphore: asyncio.Semaphore,
        fetched_at: datetime,
    ) -> FetchedCandidate | None:
        try:
            canonical = canonicalize_url(entry.url)
        except ValueError:
            return None

        readme_text = await self._try_fetch_readme(entry.repo_full_name, semaphore)
        clean_desc = sanitize_html_to_text(entry.description, max_chars=2000)

        meta_bits = [f"Repository: {entry.repo_full_name}"]
        if entry.language:
            meta_bits.append(f"Language: {entry.language}")
        meta_bits.append(f"Stars: {entry.stars}")
        if entry.stars_today > 0:
            meta_bits.append(f"Stars today: {entry.stars_today}")
        if entry.forks > 0:
            meta_bits.append(f"Forks: {entry.forks}")

        body_parts: list[str] = [" · ".join(meta_bits)]
        if clean_desc:
            body_parts.append(clean_desc)
        if readme_text:
            body_parts.append(readme_text)

        final_text = "\n\n".join(body_parts)[: self._max_content_chars]
        metadata: dict[str, object] = {
            "repo_full_name": entry.repo_full_name,
            "stars": entry.stars,
            "forks": entry.forks,
            "stars_today": entry.stars_today,
            "discussion_url": canonical,
        }
        if entry.language:
            metadata["language"] = entry.language

        return FetchedCandidate(
            source_id=source.id,
            source_type=source.source_type,
            source_name=source.name,
            canonical_url=canonical,
            url_hash=compute_url_hash(canonical),
            title=entry.repo_full_name,
            raw_content=final_text or entry.repo_full_name,
            simhash=compute_simhash(f"{entry.repo_full_name}\n{final_text[:2000]}"),
            published_at=fetched_at,
            fetched_at=fetched_at,
            metadata_json=metadata,
        )

    async def _try_fetch_readme(self, repo_full_name: str, semaphore: asyncio.Semaphore) -> str:
        readme_urls = (
            f"https://raw.githubusercontent.com/{repo_full_name}/HEAD/README.md",
            f"https://raw.githubusercontent.com/{repo_full_name}/main/README.md",
        )
        async with semaphore:
            for readme_url in readme_urls:
                try:
                    response = await safe_http_get(
                        self._client,
                        readme_url,
                        timeout_seconds=self._timeout_seconds,
                        headers={"User-Agent": USER_AGENT},
                        host_resolver=self._host_resolver,
                    )
                    if response.status_code == 200 and response.text.strip():
                        return sanitize_article_body(
                            response.text, max_chars=min(self._max_content_chars, 8000)
                        )
                except (httpx.HTTPError, UnsafeOutboundUrlError):
                    return ""
        return ""
