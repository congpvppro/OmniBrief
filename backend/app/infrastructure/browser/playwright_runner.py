"""Isolated headless Playwright runner with per-domain concurrency, pacing, and cleanup."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from time import monotonic
from typing import Protocol
from urllib.parse import urlparse

from playwright.async_api import Browser, Playwright, async_playwright
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from app.infrastructure.http_safety import HostResolver, validate_outbound_url

_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class BrowserFetchResult:
    """Rendered page snapshot captured inside an isolated Playwright BrowserContext."""

    url: str
    final_url: str
    status_code: int
    html: str
    text: str


class BrowserPageFetcher(Protocol):
    """Port implemented by headless browser runners for JS/cookie-gated sources (`ING-02`)."""

    async def fetch_page(
        self,
        url: str,
        *,
        cookies: Sequence[Mapping[str, object]] = (),
        wait_selector: str | None = None,
        scroll_steps: int = 0,
    ) -> BrowserFetchResult: ...

    async def aclose(self) -> None: ...


def _sanitize_cookies_for_context(
    cookies: Sequence[Mapping[str, object]],
    *,
    default_domain: str,
) -> list[dict[str, object]]:
    sanitized: list[dict[str, object]] = []
    for raw in cookies:
        name = raw.get("name")
        value = raw.get("value")
        if not isinstance(name, str) or not name.strip() or not isinstance(value, str):
            continue
        domain = raw.get("domain")
        resolved_domain = (
            domain.strip() if isinstance(domain, str) and domain.strip() else default_domain
        )
        path = raw.get("path")
        resolved_path = path.strip() if isinstance(path, str) and path.strip() else "/"
        cookie: dict[str, object] = {
            "name": name.strip(),
            "value": value,
            "domain": resolved_domain,
            "path": resolved_path,
        }
        if isinstance(raw.get("secure"), bool):
            cookie["secure"] = raw["secure"]
        if isinstance(raw.get("httpOnly"), bool):
            cookie["httpOnly"] = raw["httpOnly"]
        same_site = raw.get("sameSite")
        if isinstance(same_site, str) and same_site in {"Strict", "Lax", "None"}:
            cookie["sameSite"] = same_site
        sanitized.append(cookie)
    return sanitized


class PlaywrightBrowserRunner:
    """Single-browser Playwright adapter enforcing SSRF checks, domain limits, and cleanup."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 25.0,
        domain_concurrency: int = 1,
        min_delay_seconds: float = 2.0,
        host_resolver: HostResolver | None = None,
        user_agent: str = _DEFAULT_USER_AGENT,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._domain_concurrency = max(1, domain_concurrency)
        self._min_delay_seconds = max(0.0, min_delay_seconds)
        self._host_resolver = host_resolver
        self._user_agent = user_agent

        self._browser_lock = asyncio.Lock()
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._domain_semaphores: dict[str, asyncio.Semaphore] = {}
        self._domain_rate_locks: dict[str, asyncio.Lock] = {}
        self._domain_last_request: dict[str, float] = {}

    async def _ensure_browser(self) -> Browser:
        if self._browser is not None and self._browser.is_connected():
            return self._browser
        async with self._browser_lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            if self._playwright is None:
                self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(headless=True)
            return self._browser

    def _get_domain_guards(self, hostname: str) -> tuple[asyncio.Semaphore, asyncio.Lock]:
        sem = self._domain_semaphores.get(hostname)
        if sem is None:
            sem = asyncio.Semaphore(self._domain_concurrency)
            self._domain_semaphores[hostname] = sem
        lock = self._domain_rate_locks.get(hostname)
        if lock is None:
            lock = asyncio.Lock()
            self._domain_rate_locks[hostname] = lock
        return sem, lock

    async def _pace_domain(self, hostname: str, rate_lock: asyncio.Lock) -> None:
        if self._min_delay_seconds <= 0:
            return
        async with rate_lock:
            now = monotonic()
            last = self._domain_last_request.get(hostname)
            if last is not None:
                remaining = self._min_delay_seconds - (now - last)
                if remaining > 0:
                    await asyncio.sleep(remaining)
            self._domain_last_request[hostname] = monotonic()

    async def fetch_page(
        self,
        url: str,
        *,
        cookies: Sequence[Mapping[str, object]] = (),
        wait_selector: str | None = None,
        scroll_steps: int = 0,
    ) -> BrowserFetchResult:
        """Render an outbound public URL inside an ephemeral isolated BrowserContext."""
        checked_url = await validate_outbound_url(url, host_resolver=self._host_resolver)
        parsed = urlparse(checked_url)
        hostname = (parsed.hostname or "").lower()
        sem, rate_lock = self._get_domain_guards(hostname)

        async with sem:
            await self._pace_domain(hostname, rate_lock)
            browser = await self._ensure_browser()
            context = await browser.new_context(
                user_agent=self._user_agent,
                viewport={"width": 1280, "height": 900},
            )
            page = await context.new_page()
            try:
                page.set_default_timeout(int(self._timeout_seconds * 1000))
                if cookies:
                    normalized = _sanitize_cookies_for_context(
                        cookies,
                        default_domain=f".{hostname}",
                    )
                    if normalized:
                        await context.add_cookies(normalized)  # type: ignore[arg-type]

                response = await page.goto(checked_url, wait_until="domcontentloaded")
                final_url = page.url or checked_url
                if final_url.startswith(("http://", "https://")):
                    await validate_outbound_url(final_url, host_resolver=self._host_resolver)

                if wait_selector:
                    try:
                        await page.wait_for_selector(
                            wait_selector,
                            timeout=min(int(self._timeout_seconds * 1000), 10_000),
                        )
                    except PlaywrightTimeoutError:
                        pass

                for _ in range(max(0, min(scroll_steps, 5))):
                    await page.evaluate("window.scrollBy(0, 1200)")
                    await asyncio.sleep(0.4)

                status_code = response.status if response is not None else 200
                html = await page.content()
                body_count = await page.locator("body").count()
                text = await page.inner_text("body") if body_count > 0 else ""
                return BrowserFetchResult(
                    url=checked_url,
                    final_url=final_url,
                    status_code=status_code,
                    html=html,
                    text=text,
                )
            finally:
                await page.close()
                await context.close()

    async def aclose(self) -> None:
        """Close the Playwright browser and driver runtime deterministically."""
        async with self._browser_lock:
            if self._browser is not None:
                await self._browser.close()
                self._browser = None
            if self._playwright is not None:
                await self._playwright.stop()
                self._playwright = None
