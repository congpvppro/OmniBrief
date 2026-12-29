"""Unit tests for Phase 2 Email configuration, PKCE/state OAuth flow, and token encryption."""

from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import EmailSettings, GmailOAuthSettings, JevSettings
from tests.conftest import make_test_settings


def test_email_and_provider_settings_load_cleanly_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GMAIL_OAUTH_CLIENT_ID", "")
    monkeypatch.setenv("GMAIL_OAUTH_CLIENT_SECRET", "   ")
    monkeypatch.setenv("JEV_API_KEY", "")

    settings = make_test_settings()
    gmail_oauth = GmailOAuthSettings(_env_file=None)
    jev = JevSettings(_env_file=None)
    email = EmailSettings(_env_file=None)

    assert settings.email_sync_limit == 20
    assert settings.email_fetch_more_limit == 100
    assert settings.email_gmail_rate_per_min == 100
    assert settings.email_snippet_max_chars == 2000
    assert settings.email_sync_interval_minutes == 15
    assert settings.email_scheduler_enabled is False
    assert settings.email_drain_burst == 5
    assert settings.email_drain_interval_seconds == 310
    assert settings.email_drain_concurrency == 1

    assert gmail_oauth.client_id is None
    assert gmail_oauth.client_secret is None
    assert gmail_oauth.is_configured is False
    assert gmail_oauth.redirect_uri == "http://localhost:8000/api/v1/email/oauth/callback"
    assert gmail_oauth.frontend_redirect_url == "http://localhost:5173/?tab=emails"

    assert jev.base_url == "https://ai-gateway.vercel.sh/typesafe/v1/systemone"
    assert jev.api_key is None
    assert jev.model == "typesafe-ai/jev"

    assert email.classifier_provider == "auto"


def test_build_container_in_test_env_ignores_dotenv_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.bootstrap import build_container
    from tests.conftest import (
        FakeDatabaseHealthChecker,
        InMemoryEmailRepository,
        InMemoryJobRepository,
        InMemoryNewsRepository,
    )

    for env_key in (
        "LLM_API_KEY",
        "EMBEDDING_API_KEY",
        "GMAIL_OAUTH_CLIENT_ID",
        "GMAIL_OAUTH_CLIENT_SECRET",
        "JEV_API_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)

    container = build_container(
        settings=make_test_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        job_repository=InMemoryJobRepository(),
    )
    assert container.jev_settings.api_key is None
    assert container.gmail_oauth_settings.is_configured is False


def test_gmail_oauth_settings_detects_configured_credentials() -> None:
    gmail_oauth = GmailOAuthSettings(
        _env_file=None,
        client_id="gmail-client-id",
        client_secret=SecretStr("gmail-client-secret"),
    )
    assert gmail_oauth.is_configured is True

    with pytest.raises(ValidationError):
        make_test_settings(email_sync_limit=0)


def test_pkce_state_and_gmail_readonly_scope_validation() -> None:
    from app.modules.email.domain import (
        GMAIL_READONLY_SCOPE,
        build_gmail_authorize_url,
        compute_pkce_challenge,
        generate_oauth_state,
        generate_pkce_verifier,
        is_invalid_grant_error,
        validate_gmail_scopes,
    )

    verifier = generate_pkce_verifier()
    challenge = compute_pkce_challenge(verifier)
    state = generate_oauth_state()

    assert len(verifier) >= 43
    assert len(challenge) >= 43
    assert challenge != verifier
    assert len(state) >= 32

    auth_url = build_gmail_authorize_url(
        auth_base_url="https://accounts.google.com/o/oauth2/v2/auth",
        client_id="client-123",
        redirect_uri="http://localhost:8000/api/v1/email/oauth/callback",
        state=state,
        code_challenge=challenge,
    )
    assert f"scope={GMAIL_READONLY_SCOPE.replace(':', '%3A').replace('/', '%2F')}" in auth_url
    assert "access_type=offline" in auth_url
    assert "prompt=consent" in auth_url
    assert "code_challenge_method=S256" in auth_url
    assert f"code_challenge={challenge}" in auth_url
    assert f"state={state}" in auth_url

    assert validate_gmail_scopes(GMAIL_READONLY_SCOPE) == [GMAIL_READONLY_SCOPE]
    assert is_invalid_grant_error("invalid_grant") is True
    assert is_invalid_grant_error("access_denied") is False

    with pytest.raises(ValueError, match="read-only"):
        validate_gmail_scopes("https://www.googleapis.com/auth/gmail.modify")
    with pytest.raises(ValueError, match="gmail.readonly"):
        validate_gmail_scopes("openid email")
