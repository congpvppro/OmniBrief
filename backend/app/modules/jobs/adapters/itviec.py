"""Track 3 Vietnam native adapter for ITViec (`itviec.com/it-jobs`) with Playwright fallback.

Wire contract (`TEST-09`): ITViec listings pages embed schema.org `JobPosting` JSON-LD
(`validThrough`, `datePosted`, `hiringOrganization`) alongside `.job-card` HTML containers
(`.company-name`, `.salary`, `.working-place`, `.tag-list .itag`, `.job-description`).
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from urllib.parse import quote_plus, urljoin

import httpx
from bs4 import BeautifulSoup, Tag

from app.infrastructure.browser.playwright_runner import BrowserPageFetcher
from app.infrastructure.http_safety import HostResolver
from app.modules.jobs.adapters.common import (
    JobBoardHttpError,
    http_request_with_retries,
    map_vn_work_mode,
    parse_utc_datetime,
    pick_safe_apply_url,
)
from app.modules.jobs.ports import BoardFetchResult, JobWatchRecord, RawJobCandidate

_ITVIEC_BASE_URL = "https://itviec.com"
_ITVIEC_SEARCH_URL = "https://itviec.com/it-jobs"
_CLOUDFLARE_HINTS = ("just a moment", "cf-browser-verification", "attention required! | cloudflare")


def _build_search_url(keyword: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", keyword.lower()).strip("-")
    if slug:
        return f"{_ITVIEC_SEARCH_URL}/{slug}"
    return f"{_ITVIEC_SEARCH_URL}?query={quote_plus(keyword)}"


def _extract_json_ld_by_url(soup: BeautifulSoup) -> dict[str, dict[str, object]]:
    by_url: dict[str, dict[str, object]] = {}
    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw_text = script.string or script.get_text() or ""
        if not raw_text.strip():
            continue
        try:
            decoded: object = json.loads(raw_text)
        except (ValueError, json.JSONDecodeError):
            continue

        nodes: list[object] = decoded if isinstance(decoded, list) else [decoded]
        for node in list(nodes):
            if isinstance(node, dict) and node.get("@type") == "ItemList":
                items = node.get("itemListElement")
                if isinstance(items, list):
                    nodes.extend(items)

        for node in nodes:
            if not isinstance(node, dict):
                continue
            item = node.get("item") if isinstance(node.get("item"), dict) else node
            if not isinstance(item, dict) or item.get("@type") != "JobPosting":
                continue
            raw_url = item.get("url")
            if isinstance(raw_url, str) and raw_url.strip():
                by_url[raw_url.strip()] = item
    return by_url


def _first_text(card: Tag, selectors: tuple[str, ...]) -> str | None:
    for selector in selectors:
        found = card.select_one(selector)
        if found is not None:
            text = " ".join(found.get_text(" ", strip=True).split())
            if text:
                return text
    return None


def _extract_card_href(card: Tag) -> str | None:
    for selector in (
        "h3 a[href]",
        "h2 a[href]",
        "a.job-title[href]",
        "a[href*='/it-jobs/']",
    ):
        link = card.select_one(selector)
        if link is not None:
            href = link.get("href")
            if isinstance(href, str) and href.strip():
                return href.strip()
    data_url = card.get("data-url")
    if isinstance(data_url, str) and data_url.strip():
        return data_url.strip()
    return None


def _extract_tags(card: Tag) -> tuple[str, ...]:
    tags: list[str] = []
    for elem in card.select(".tag-list a, .tag-list span, .iptags .tag, a.itag, .job-tags span"):
        text = " ".join(elem.get_text(" ", strip=True).split())
        if text:
            tags.append(text)
    return tuple(dict.fromkeys(tags))


class ItViecAdapter:
    """Bounded `JobSourceAdapter` for ITViec HTML listings with optional Playwright fallback."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        timeout_seconds: float = 20.0,
        max_retries: int = 1,
        browser_fetcher: BrowserPageFetcher | None = None,
        host_resolver: HostResolver | None = None,
    ) -> None:
        self._client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._browser_fetcher = browser_fetcher
        self._host_resolver = host_resolver

    @property
    def board_name(self) -> str:
        return "itviec"

    async def _fetch_html(self, url: str) -> str:
        try:
            response = await http_request_with_retries(
                self._client,
                "GET",
                url,
                timeout_seconds=self._timeout_seconds,
                max_retries=self._max_retries,
                headers={"Accept": "text/html,application/xhtml+xml"},
                host_resolver=self._host_resolver,
            )
            html = response.text
            lowered = html.lower()
            if any(hint in lowered for hint in _CLOUDFLARE_HINTS):
                raise JobBoardHttpError(
                    "ITViec returned Cloudflare anti-bot challenge.", status_code=403
                )
            return html
        except JobBoardHttpError as exc:
            if exc.status_code in {401, 403, 429} and self._browser_fetcher is not None:
                browser_res = await self._browser_fetcher.fetch_page(
                    url,
                    wait_selector="div.job-card, article.job-card, div.job_content",
                )
                if browser_res.status_code >= 400:
                    raise JobBoardHttpError(
                        f"ITViec Playwright fallback returned HTTP {browser_res.status_code}.",
                        status_code=browser_res.status_code,
                    ) from exc
                return browser_res.html
            raise

    async def _parse_html(self, html: str) -> list[RawJobCandidate]:
        soup = BeautifulSoup(html, "html.parser")
        json_ld_by_url = _extract_json_ld_by_url(soup)
        cards = soup.select("div.job-card, article.job-card, div.job_content, div.job")

        parsed: list[RawJobCandidate] = []
        seen_urls: set[str] = set()
        for card in cards:
            raw_href = _extract_card_href(card)
            if not raw_href:
                continue
            resolved_url = urljoin(_ITVIEC_BASE_URL, raw_href)
            apply_url = await pick_safe_apply_url(
                (resolved_url,),
                host_resolver=self._host_resolver,
            )
            if not apply_url or apply_url in seen_urls:
                continue

            ld = json_ld_by_url.get(apply_url) or json_ld_by_url.get(resolved_url) or {}
            title = _first_text(card, ("h3", "h2", "a.job-title", "[data-job-title]"))
            if not title and isinstance(ld.get("title"), str):
                title = str(ld["title"]).strip()
            if not title:
                continue
            seen_urls.add(apply_url)

            company = _first_text(card, (".company-name", "a[href*='/companies/']", ".employer"))
            if not company:
                org = ld.get("hiringOrganization")
                if isinstance(org, dict) and isinstance(org.get("name"), str):
                    company = org["name"].strip()
            company = company or "Unknown Company"

            salary_raw = _first_text(card, (".salary", ".salary-text"))
            location_raw = _first_text(card, (".working-place", ".location", ".city"))
            description_raw = _first_text(card, (".job-description", ".description")) or ""
            if isinstance(ld.get("description"), str) and len(str(ld["description"])) > len(
                description_raw
            ):
                description_raw = str(ld["description"])

            raw_expires = card.get("data-expires-at") or ld.get("validThrough")
            expires_at: datetime | None = parse_utc_datetime(raw_expires)
            posted_at: datetime | None = parse_utc_datetime(ld.get("datePosted"))

            job_id = card.get("data-job-id") or card.get("data-search--job-selection-job-id-value")
            tags = _extract_tags(card)
            work_mode_native = map_vn_work_mode(location_raw)

            parsed.append(
                RawJobCandidate(
                    board="itviec",
                    external_id=str(job_id) if job_id else None,
                    apply_url=apply_url,
                    title=title,
                    company=company,
                    location_raw=location_raw,
                    country="Vietnam",
                    description_raw=description_raw,
                    posted_at=posted_at,
                    expires_at=expires_at,
                    salary_raw=salary_raw,
                    source_tags=tags,
                    native_work_mode=work_mode_native,
                    raw_metadata={
                        "board": "itviec",
                        "expires_at": expires_at.isoformat() if expires_at else None,
                    },
                )
            )
        return parsed

    async def fetch(
        self,
        *,
        watch: JobWatchRecord,
        results_limit: int,
    ) -> BoardFetchResult:
        """Fetch ITViec IT openings over HTTP with optional Playwright fallback."""
        keywords = [kw.strip() for kw in watch.keywords if kw.strip()][:2]
        if not keywords:
            keywords = ["AI Engineer"]

        candidates: list[RawJobCandidate] = []
        seen_urls: set[str] = set()
        errors: list[str] = []

        for kw in keywords:
            search_url = _build_search_url(kw)
            try:
                html = await self._fetch_html(search_url)
                page_candidates = await self._parse_html(html)
                for cand in page_candidates:
                    if cand.apply_url in seen_urls:
                        continue
                    seen_urls.add(cand.apply_url)
                    candidates.append(cand)
                    if len(candidates) >= results_limit:
                        break
            except JobBoardHttpError as exc:
                errors.append(f"itviec error: {exc}")
            except Exception as exc:  # noqa: BLE001 - isolate board failures
                errors.append(f"itviec error ({type(exc).__name__}): {exc}")

            if len(candidates) >= results_limit:
                break

        if not candidates and errors:
            return BoardFetchResult(
                board="itviec",
                candidates=(),
                board_scan_complete=False,
                error=errors[0],
            )

        return BoardFetchResult(
            board="itviec",
            candidates=tuple(candidates[:results_limit]),
            board_scan_complete=False,
            error=errors[0] if errors and not candidates else None,
        )
