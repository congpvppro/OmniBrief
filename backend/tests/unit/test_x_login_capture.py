"""Unit tests for the interactive X login cookie capture helper script."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import playwright.async_api as playwright_async_api
import pytest

from app.core.crypto import SecretBox
from app.infrastructure.browser import x_interactive_login
from app.modules.news.domain import DEFAULT_PHASE15_SOURCES
from tests.conftest import DEFAULT_TEST_OWNER_ID, InMemoryNewsRepository, make_test_settings


def _load_capture_module() -> ModuleType:
    script_path = Path(__file__).resolve().parents[3] / "scripts" / "x_login_capture.py"
    spec = importlib.util.spec_from_file_location("x_login_capture", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_extract_x_auth_cookies_prefers_x_domain_and_requires_both_tokens() -> None:
    module = _load_capture_module()

    # Missing ct0 -> incomplete session -> returns empty list
    assert (
        module.extract_x_auth_cookies(
            [{"name": "auth_token", "value": "tok-only", "domain": ".x.com"}]
        )
        == []
    )
    # Blank token -> rejected
    assert (
        module.extract_x_auth_cookies(
            [
                {"name": "auth_token", "value": "   ", "domain": ".x.com"},
                {"name": "ct0", "value": "csrf", "domain": ".x.com"},
            ]
        )
        == []
    )
    # Unrelated third-party domain ignored
    assert (
        module.extract_x_auth_cookies(
            [
                {"name": "auth_token", "value": "evil", "domain": ".evil.example"},
                {"name": "ct0", "value": "evil", "domain": ".evil.example"},
            ]
        )
        == []
    )

    # Prefers .x.com over .twitter.com when both exist
    extracted = module.extract_x_auth_cookies(
        [
            {"name": "auth_token", "value": "old-twitter-auth", "domain": ".twitter.com"},
            {
                "name": "auth_token",
                "value": "fresh-x-auth",
                "domain": ".x.com",
                "path": "/",
                "httpOnly": True,
                "secure": True,
            },
            {"name": "ct0", "value": "fresh-x-ct0", "domain": ".x.com", "secure": True},
            {"name": "guest_id", "value": "ignored", "domain": ".x.com"},
        ]
    )
    assert extracted == [
        {
            "name": "auth_token",
            "value": "fresh-x-auth",
            "domain": ".x.com",
            "path": "/",
            "secure": True,
            "httpOnly": True,
        },
        {
            "name": "ct0",
            "value": "fresh-x-ct0",
            "domain": ".x.com",
            "path": "/",
            "secure": True,
        },
    ]


@pytest.mark.asyncio
async def test_persist_captured_x_cookies_encrypts_and_optionally_enables_x_sources() -> None:
    module = _load_capture_module()
    repo = InMemoryNewsRepository()
    await repo.seed_default_sources(DEFAULT_PHASE15_SOURCES)
    settings = make_test_settings()

    cookies = [
        {
            "name": "auth_token",
            "value": "secret-captured-auth-token",
            "domain": ".x.com",
            "path": "/",
            "secure": True,
            "httpOnly": True,
        },
        {
            "name": "ct0",
            "value": "secret-captured-ct0",
            "domain": ".x.com",
            "path": "/",
            "secure": True,
        },
    ]

    # Without enable_x_sources: saves encrypted credential, leaves x_kol sources disabled
    saved_first, enabled_first = await module.persist_captured_x_cookies(
        cookies=cookies,
        settings=settings,
        repository=repo,
        enable_x_sources=False,
    )
    assert saved_first.provider == "x"
    assert saved_first.status == "connected"
    assert saved_first.cookie_count == 2
    assert enabled_first == 0

    stored = repo.scraper_credentials[(DEFAULT_TEST_OWNER_ID, "x")]
    assert stored.encrypted_payload.startswith("v1:")
    assert "secret-captured-auth-token" not in stored.encrypted_payload
    assert "secret-captured-ct0" not in stored.encrypted_payload

    box = SecretBox(settings.effective_credential_secret)
    decrypted = box.decrypt_json(stored.encrypted_payload)
    assert decrypted == {"cookies": cookies}
    assert all(not src.is_enabled for src in repo.sources.values() if src.source_type == "x_kol")

    # With enable_x_sources=True: enables all disabled x_kol sources
    saved_second, enabled_second = await module.persist_captured_x_cookies(
        cookies=cookies,
        settings=settings,
        repository=repo,
        enable_x_sources=True,
    )
    assert saved_second.status == "connected"
    expected_x_count = sum(1 for seed in DEFAULT_PHASE15_SOURCES if seed.source_type == "x_kol")
    assert enabled_second == expected_x_count
    assert all(src.is_enabled for src in repo.sources.values() if src.source_type == "x_kol")


class _FakePage:
    def __init__(self, *, close_on_poll: int | None = None) -> None:
        self._closed = False
        self._close_on_poll = close_on_poll
        self._polls = 0
        self.brought_to_front = False

    def is_closed(self) -> bool:
        return self._closed

    async def goto(self, url: str, **kwargs: object) -> None:
        _ = (url, kwargs)

    async def bring_to_front(self) -> None:
        self.brought_to_front = True


class _FakeContext:
    def __init__(
        self,
        *,
        pages: list[_FakePage] | None = None,
        cookies_fn: object = None,
    ) -> None:
        self.pages: list[_FakePage] = pages if pages is not None else [_FakePage()]
        self._cookies_fn = cookies_fn
        self._poll_count = 0

    async def new_page(self) -> _FakePage:
        return self.pages[0]

    async def cookies(self, urls: list[str] | None = None) -> list[dict[str, object]]:
        _ = urls
        self._poll_count += 1
        for page in self.pages:
            if page._close_on_poll is not None and self._poll_count >= page._close_on_poll:
                page._closed = True
        if callable(self._cookies_fn):
            return list(self._cookies_fn(self._poll_count, self.pages))
        return []

    async def close(self) -> None:
        for page in self.pages:
            page._closed = True


class _FakeBrowser:
    def __init__(self, context: _FakeContext) -> None:
        self._context = context
        self.closed = False

    async def new_context(self, **kwargs: object) -> _FakeContext:
        _ = kwargs
        return self._context

    async def close(self) -> None:
        self.closed = True


def _make_fake_playwright_ctx(
    context: _FakeContext,
    *,
    fail_chrome_channel: bool = False,
) -> tuple[object, list[dict[str, object]]]:
    launch_calls: list[dict[str, object]] = []
    browser = _FakeBrowser(context)

    class _FakeChromium:
        async def launch(self, **kwargs: object) -> _FakeBrowser:
            launch_calls.append(dict(kwargs))
            if fail_chrome_channel and kwargs.get("channel") == "chrome":
                raise playwright_async_api.Error("Chrome channel not installed")
            return browser

    class _FakePlaywright:
        def __init__(self) -> None:
            self.chromium = _FakeChromium()

    class _FakeAsyncPlaywrightCM:
        async def __aenter__(self) -> _FakePlaywright:
            return _FakePlaywright()

        async def __aexit__(self, *args: object) -> None:
            _ = args

    return (lambda: _FakeAsyncPlaywrightCM()), launch_calls


def test_is_interactive_desktop_name_classification() -> None:
    assert x_interactive_login.is_interactive_desktop_name(None) is True
    assert x_interactive_login.is_interactive_desktop_name("") is True
    assert x_interactive_login.is_interactive_desktop_name("Default") is True
    assert x_interactive_login.is_interactive_desktop_name(r"WinSta0\Default") is True
    assert x_interactive_login.is_interactive_desktop_name("exebox-ABC") is False
    assert x_interactive_login.is_interactive_desktop_name(r"WinSta0\exebox-ABC") is False
    assert x_interactive_login.is_interactive_desktop_name("Service-0x0-3e7$") is False


def test_ensure_interactive_display_available_rejects_isolated_desktop_and_headless_linux() -> None:
    # Windows isolated desktop -> raises InteractiveDisplayUnavailableError
    with pytest.raises(x_interactive_login.InteractiveDisplayUnavailableError):
        x_interactive_login.ensure_interactive_display_available(
            platform="win32",
            windows_desktop="exebox-YT6QJ634",
        )

    # Windows interactive desktops -> succeeds
    x_interactive_login.ensure_interactive_display_available(
        platform="win32",
        windows_desktop="Default",
    )
    x_interactive_login.ensure_interactive_display_available(
        platform="win32",
        windows_desktop="",
    )

    # Linux headless without DISPLAY/WAYLAND_DISPLAY -> raises InteractiveDisplayUnavailableError
    with pytest.raises(x_interactive_login.InteractiveDisplayUnavailableError):
        x_interactive_login.ensure_interactive_display_available(
            platform="linux",
            env={},
        )

    # Linux with DISPLAY -> succeeds
    x_interactive_login.ensure_interactive_display_available(
        platform="linux",
        env={"DISPLAY": ":0"},
    )


@pytest.mark.asyncio
async def test_capture_x_cookies_interactive_raises_timeout_not_closed_when_deadline_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = _FakeContext(pages=[_FakePage()], cookies_fn=lambda _n, _p: [])
    fake_pw_factory, _ = _make_fake_playwright_ctx(context)
    monkeypatch.setattr(playwright_async_api, "async_playwright", fake_pw_factory)
    monkeypatch.setattr(
        x_interactive_login,
        "ensure_interactive_display_available",
        lambda **_kwargs: None,
    )

    with pytest.raises(TimeoutError):
        await x_interactive_login.capture_x_cookies_interactive(timeout_seconds=0.05)


@pytest.mark.asyncio
async def test_capture_x_cookies_interactive_detects_user_close_and_allows_popup_tabs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        x_interactive_login,
        "ensure_interactive_display_available",
        lambda **_kwargs: None,
    )

    # Case A: user closes the only page during polling -> RuntimeError("Browser window closed...")
    only_page = _FakePage(close_on_poll=1)
    ctx_closed = _FakeContext(pages=[only_page], cookies_fn=lambda _n, _p: [])
    fake_pw_closed, _ = _make_fake_playwright_ctx(ctx_closed)
    monkeypatch.setattr(playwright_async_api, "async_playwright", fake_pw_closed)

    with pytest.raises(RuntimeError, match="Browser window closed"):
        await x_interactive_login.capture_x_cookies_interactive(timeout_seconds=2.0)

    # Case B: initial page closes while popup tab stays open and completes login cookies
    primary_page = _FakePage(close_on_poll=1)
    popup_page = _FakePage()

    def _popup_cookies(poll_num: int, pages: list[_FakePage]) -> list[dict[str, object]]:
        _ = pages
        if poll_num >= 2:
            return [
                {"name": "auth_token", "value": "popup-auth", "domain": ".x.com"},
                {"name": "ct0", "value": "popup-ct0", "domain": ".x.com"},
            ]
        return []

    ctx_popup = _FakeContext(pages=[primary_page, popup_page], cookies_fn=_popup_cookies)
    fake_pw_popup, _ = _make_fake_playwright_ctx(ctx_popup)
    monkeypatch.setattr(playwright_async_api, "async_playwright", fake_pw_popup)

    captured = await x_interactive_login.capture_x_cookies_interactive(timeout_seconds=3.0)
    assert [c["value"] for c in captured] == ["popup-auth", "popup-ct0"]


@pytest.mark.asyncio
async def test_capture_x_cookies_interactive_prefers_chrome_channel_with_chromium_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        x_interactive_login,
        "ensure_interactive_display_available",
        lambda **_kwargs: None,
    )
    cookies_payload = [
        {"name": "auth_token", "value": "fallback-auth", "domain": ".x.com"},
        {"name": "ct0", "value": "fallback-ct0", "domain": ".x.com"},
    ]
    ctx = _FakeContext(pages=[_FakePage()], cookies_fn=lambda _n, _p: cookies_payload)
    fake_pw_factory, launch_calls = _make_fake_playwright_ctx(ctx, fail_chrome_channel=True)
    monkeypatch.setattr(playwright_async_api, "async_playwright", fake_pw_factory)

    captured = await x_interactive_login.capture_x_cookies_interactive(timeout_seconds=2.0)
    assert [c["value"] for c in captured] == ["fallback-auth", "fallback-ct0"]
    assert launch_calls == [
        {"headless": False, "channel": "chrome"},
        {"headless": False},
    ]
