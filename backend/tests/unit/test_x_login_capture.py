"""Unit tests for the interactive X login cookie capture helper script."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from app.core.crypto import SecretBox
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
