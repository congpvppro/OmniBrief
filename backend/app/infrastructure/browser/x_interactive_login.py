"""Interactive Playwright browser login adapter for capturing X (`auth_token`, `ct0`) cookies."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from time import monotonic
from typing import Protocol

DEFAULT_X_LOGIN_URL = "https://x.com/i/flow/login"
_TARGET_COOKIE_NAMES = ("auth_token", "ct0")


class XInteractiveLoginPort(Protocol):
    """Port capturing X authentication cookies via an interactive browser session."""

    async def capture(self, *, timeout_seconds: float = 180.0) -> list[dict[str, object]]: ...


def _domain_priority(domain: str) -> int:
    lowered = domain.lower().lstrip(".")
    if lowered == "x.com" or lowered.endswith(".x.com"):
        return 2
    if lowered == "twitter.com" or lowered.endswith(".twitter.com"):
        return 1
    return 0


def extract_x_auth_cookies(raw_cookies: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Extract normalized `auth_token` and `ct0` cookies, preferring `x.com` domains."""
    best_by_name: dict[str, tuple[int, dict[str, object]]] = {}
    for raw in raw_cookies:
        raw_name = raw.get("name")
        raw_value = raw.get("value")
        if not isinstance(raw_name, str) or not isinstance(raw_value, str):
            continue
        name = raw_name.strip()
        value = raw_value.strip()
        if name not in _TARGET_COOKIE_NAMES or not value:
            continue

        raw_domain = raw.get("domain")
        domain = (
            raw_domain.strip() if isinstance(raw_domain, str) and raw_domain.strip() else ".x.com"
        )
        priority = _domain_priority(domain)
        if priority == 0:
            continue

        path = raw.get("path")
        resolved_path = path.strip() if isinstance(path, str) and path.strip() else "/"
        entry: dict[str, object] = {
            "name": name,
            "value": value,
            "domain": ".x.com",
            "path": resolved_path,
        }
        if isinstance(raw.get("secure"), bool):
            entry["secure"] = raw["secure"]
        if isinstance(raw.get("httpOnly"), bool):
            entry["httpOnly"] = raw["httpOnly"]
        same_site = raw.get("sameSite")
        if isinstance(same_site, str) and same_site in {"Strict", "Lax", "None"}:
            entry["sameSite"] = same_site

        existing = best_by_name.get(name)
        if existing is None or priority >= existing[0]:
            best_by_name[name] = (priority, entry)

    if not all(cookie_name in best_by_name for cookie_name in _TARGET_COOKIE_NAMES):
        return []
    return [best_by_name["auth_token"][1], best_by_name["ct0"][1]]


async def capture_x_cookies_interactive(
    *,
    login_url: str = DEFAULT_X_LOGIN_URL,
    timeout_seconds: float = 300.0,
) -> list[dict[str, object]]:
    """Open a visible Chromium window for Owner X login and capture auth cookies."""
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import async_playwright

    deadline = monotonic() + max(5.0, timeout_seconds)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False)
        context = await browser.new_context(viewport={"width": 1280, "height": 860})
        page = await context.new_page()
        try:
            await page.goto(login_url, wait_until="domcontentloaded")
            while monotonic() < deadline:
                if page.is_closed():
                    break
                raw_cookies = await context.cookies(["https://x.com", "https://twitter.com"])
                captured = extract_x_auth_cookies(raw_cookies)
                if captured:
                    return captured
                await asyncio.sleep(1.0)
        except PlaywrightError as exc:
            raise RuntimeError(
                "Browser window closed before X login cookies were captured."
            ) from exc
        finally:
            try:
                await context.close()
            finally:
                await browser.close()

    if page.is_closed():
        raise RuntimeError("Browser window closed before X login cookies were captured.")
    raise TimeoutError(
        f"Timed out after {int(timeout_seconds)}s waiting for X login (`auth_token` + `ct0`)."
    )


class PlaywrightInteractiveXLogin:
    """Headed Playwright adapter capturing X session cookies for local desktop usage."""

    def __init__(self, *, login_url: str = DEFAULT_X_LOGIN_URL) -> None:
        self._login_url = login_url

    async def capture(self, *, timeout_seconds: float = 180.0) -> list[dict[str, object]]:
        """Launch visible Chromium for X sign-in and return extracted auth cookies."""
        return await capture_x_cookies_interactive(
            login_url=self._login_url,
            timeout_seconds=timeout_seconds,
        )
