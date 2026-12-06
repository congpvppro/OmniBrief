"""Interactive Playwright browser login adapter for capturing X (`auth_token`, `ct0`) cookies."""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes as wintypes
import os
import sys
from collections.abc import Mapping, Sequence
from time import monotonic
from typing import Any, Protocol

DEFAULT_X_LOGIN_URL = "https://x.com/i/flow/login"
_TARGET_COOKIE_NAMES = ("auth_token", "ct0")
_UNAVAILABLE_DISPLAY_GUIDANCE = (
    "The backend server is running in a background/isolated desktop session and cannot open "
    "a visible browser window. Start the backend from your own desktop terminal, run "
    "`scripts/x_login_capture.py --enable-x-sources` in your terminal, or paste auth_token "
    "and ct0 manually below."
)


class InteractiveDisplayUnavailableError(RuntimeError):
    """Raised when the current backend process has no interactive desktop display."""


class XInteractiveLoginPort(Protocol):
    """Port capturing X authentication cookies via an interactive browser session."""

    async def capture(self, *, timeout_seconds: float = 180.0) -> list[dict[str, object]]: ...


class _StartupInfoW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_byte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


def is_interactive_desktop_name(desktop_name: str | None) -> bool:
    """Return True if a Windows STARTUPINFO desktop name refers to an interactive desktop."""
    if desktop_name is None or not desktop_name.strip():
        return True
    segment = desktop_name.rsplit("\\", 1)[-1].strip().lower()
    return segment == "default"


def get_windows_startup_desktop() -> str | None:
    """Inspect current process Windows STARTUPINFO lpDesktop without raising on non-Windows."""
    if sys.platform != "win32":
        return None
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    try:
        startup_info = _StartupInfoW()
        startup_info.cb = ctypes.sizeof(_StartupInfoW)
        windll.kernel32.GetStartupInfoW(ctypes.byref(startup_info))
        raw_desktop = startup_info.lpDesktop
        return str(raw_desktop) if raw_desktop else None
    except (OSError, AttributeError):
        return None


def ensure_interactive_display_available(
    *,
    platform: str | None = None,
    windows_desktop: str | None = None,
    env: Mapping[str, str] | None = None,
) -> None:
    """Fail fast if this process runs in an isolated Windows desktop or headless Linux env."""
    resolved_platform = platform if platform is not None else sys.platform
    if resolved_platform == "win32":
        desktop = windows_desktop if windows_desktop is not None else get_windows_startup_desktop()
        if not is_interactive_desktop_name(desktop):
            raise InteractiveDisplayUnavailableError(_UNAVAILABLE_DISPLAY_GUIDANCE)
        return

    if resolved_platform.startswith("linux"):
        resolved_env = env if env is not None else os.environ
        has_x11 = bool((resolved_env.get("DISPLAY") or "").strip())
        has_wayland = bool((resolved_env.get("WAYLAND_DISPLAY") or "").strip())
        if not has_x11 and not has_wayland:
            raise InteractiveDisplayUnavailableError(_UNAVAILABLE_DISPLAY_GUIDANCE)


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


async def _launch_visible_chromium(pw: Any, playwright_error_cls: type[Exception]) -> Any:
    """Prefer system Chrome channel for faster X hydration; fall back to bundled Chromium."""
    try:
        return await pw.chromium.launch(headless=False, channel="chrome")
    except playwright_error_cls:
        return await pw.chromium.launch(headless=False)


def _all_pages_closed(context: Any, primary_page: Any) -> bool:
    pages = getattr(context, "pages", None)
    if isinstance(pages, Sequence):
        if len(pages) == 0:
            return True
        return all(bool(p.is_closed()) for p in pages)
    return bool(primary_page.is_closed())


async def capture_x_cookies_interactive(
    *,
    login_url: str = DEFAULT_X_LOGIN_URL,
    timeout_seconds: float = 300.0,
) -> list[dict[str, object]]:
    """Open a visible Chromium window for Owner X login and capture auth cookies."""
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import TimeoutError as PlaywrightTimeoutError
    from playwright.async_api import async_playwright

    ensure_interactive_display_available()

    effective_timeout = max(0.05, timeout_seconds)
    async with async_playwright() as pw:
        browser = await _launch_visible_chromium(pw, PlaywrightError)
        context = await browser.new_context(viewport={"width": 1280, "height": 860})
        page = await context.new_page()
        closed_by_user = False
        try:
            try:
                await page.goto(login_url, wait_until="domcontentloaded", timeout=30_000)
            except PlaywrightTimeoutError as exc:
                raise TimeoutError(
                    "Timed out loading the X login page. Check your network connection or "
                    "paste auth_token and ct0 manually."
                ) from exc
            except PlaywrightError as exc:
                if page.is_closed() or "closed" in str(exc).lower():
                    raise RuntimeError(
                        "Browser window closed before X login cookies were captured."
                    ) from exc
                raise RuntimeError(f"Unable to open X login page ({type(exc).__name__}).") from exc

            try:
                await page.bring_to_front()
            except PlaywrightError:
                pass

            deadline = monotonic() + effective_timeout
            try:
                while monotonic() < deadline:
                    if _all_pages_closed(context, page):
                        closed_by_user = True
                        break
                    raw_cookies = await context.cookies(["https://x.com", "https://twitter.com"])
                    captured = extract_x_auth_cookies(raw_cookies)
                    if captured:
                        return captured
                    if _all_pages_closed(context, page):
                        closed_by_user = True
                        break
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        break
                    await asyncio.sleep(min(0.5, remaining))
            except PlaywrightError as exc:
                lowered = str(exc).lower()
                if _all_pages_closed(context, page) or "closed" in lowered or "target" in lowered:
                    raise RuntimeError(
                        "Browser window closed before X login cookies were captured."
                    ) from exc
                raise RuntimeError(
                    f"Interactive X browser session interrupted ({type(exc).__name__})."
                ) from exc
        finally:
            try:
                await context.close()
            except PlaywrightError:
                pass
            try:
                await browser.close()
            except PlaywrightError:
                pass

    if closed_by_user:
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
