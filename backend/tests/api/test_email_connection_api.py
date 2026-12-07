"""HTTP API tests for read-only Gmail OAuth connection lifecycle and auth enforcement."""

from __future__ import annotations

from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

from app.core.crypto import SecretBox
from app.main import create_app
from app.modules.email.domain import GMAIL_READONLY_SCOPE, OAUTH_COOKIE_NAME
from app.modules.email.oauth import HttpGmailOAuthClient
from app.modules.email.ports import EmailSummaryRecord
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    FakeGmailOAuthClient,
    InMemoryEmailRepository,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_gmail_oauth_settings,
    make_test_llm_settings,
    make_test_settings,
)


async def _login_owner(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_email_connection_endpoints_require_verified_actor_401() -> None:
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        gmail_oauth_client=FakeGmailOAuthClient(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            for method, path in (
                ("GET", "/api/v1/email/connection"),
                ("POST", "/api/v1/email/oauth/start"),
                ("GET", "/api/v1/email/oauth/callback?code=c&state=s"),
                ("POST", "/api/v1/email/disconnect"),
            ):
                resp = await cli.request(method, path)
                assert resp.status_code == 401
                assert resp.headers["content-type"].startswith("application/problem+json")
                assert resp.json()["code"] == "AUTH_REQUIRED"


@pytest.mark.asyncio
async def test_oauth_start_callback_json_and_redirect_and_disconnect_keep_or_purge() -> None:
    email_repo = InMemoryEmailRepository()
    oauth_client = FakeGmailOAuthClient()
    oauth_settings = make_test_gmail_oauth_settings()
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=oauth_settings,
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=email_repo,
        gmail_oauth_client=oauth_client,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost", follow_redirects=False
        ) as cli:
            await _login_owner(cli)

            initial = await cli.get("/api/v1/email/connection")
            assert initial.status_code == 200
            assert initial.json()["status"] == "disconnected"
            assert initial.json()["oauth_configured"] is True

            start_resp = await cli.post("/api/v1/email/oauth/start")
            assert start_resp.status_code == 200
            assert OAUTH_COOKIE_NAME in start_resp.cookies
            auth_url = start_resp.json()["authorize_url"]
            query = parse_qs(urlsplit(auth_url).query)
            assert query["scope"] == [GMAIL_READONLY_SCOPE]
            assert query["access_type"] == ["offline"]
            assert query["prompt"] == ["consent"]
            assert query["code_challenge_method"] == ["S256"]
            state = query["state"][0]

            # Tampered state must fail with 400 RFC 9457.
            bad_state_resp = await cli.get(
                "/api/v1/email/oauth/callback?code=abc&state=wrong-state&format=json"
            )
            assert bad_state_resp.status_code == 400
            assert bad_state_resp.json()["code"] == "GMAIL_OAUTH_STATE_INVALID"

            # Valid callback with JSON response mode.
            cb_json = await cli.get(
                f"/api/v1/email/oauth/callback?code=valid-code-1&state={state}&format=json"
            )
            assert cb_json.status_code == 200
            body = cb_json.json()
            assert body["status"] == "connected"
            assert body["gmail_address"] == "owner.inbox@gmail.com"
            assert body["scopes"] == [GMAIL_READONLY_SCOPE]
            assert "ya29" not in cb_json.text
            assert "1//fake-refresh" not in cb_json.text

            # Valid callback without JSON returns 302 to frontend_redirect_url.
            start_resp_2 = await cli.post("/api/v1/email/oauth/start")
            state_2 = parse_qs(urlsplit(start_resp_2.json()["authorize_url"]).query)["state"][0]
            cb_redirect = await cli.get(
                f"/api/v1/email/oauth/callback?code=valid-code-2&state={state_2}"
            )
            assert cb_redirect.status_code == 302
            assert cb_redirect.headers["location"] == oauth_settings.frontend_redirect_url

            # Seed local email data; disconnect with default purge_data=False keeps local emails.
            seeded_id = uuid4()
            email_repo.emails[seeded_id] = EmailSummaryRecord(
                id=seeded_id,
                owner_id=DEFAULT_TEST_OWNER_ID,
                gmail_message_id="msg-keep",
                thread_id="thread-keep",
                from_name="Sender",
                from_email="sender@example.com",
                from_domain="example.com",
                subject="Keep me by default",
                snippet="Body snippet",
                body_clean="Body text",
                received_at=datetime.now(UTC),
                is_read=False,
                tray="updates",
                topic="general",
                urgency=2,
                is_handled=False,
            )

            disc_keep = await cli.post("/api/v1/email/disconnect", json={})
            assert disc_keep.status_code == 200
            assert disc_keep.json()["status"] == "disconnected"
            assert email_repo.connections[DEFAULT_TEST_OWNER_ID].encrypted_tokens is None
            assert len(oauth_client.revoked_tokens) == 1
            assert seeded_id in email_repo.emails

            # Reconnect then disconnect with purge_data=True removes local emails.
            start_resp_3 = await cli.post("/api/v1/email/oauth/start")
            state_3 = parse_qs(urlsplit(start_resp_3.json()["authorize_url"]).query)["state"][0]
            await cli.get(
                f"/api/v1/email/oauth/callback?code=valid-code-3&state={state_3}&format=json"
            )

            disc_purge = await cli.post("/api/v1/email/disconnect", json={"purge_data": True})
            assert disc_purge.status_code == 200
            assert disc_purge.json()["status"] == "disconnected"
            assert disc_purge.json()["gmail_address"] is None
            assert email_repo.emails == {}


@pytest.mark.asyncio
async def test_http_gmail_oauth_client_invalid_grant_and_scope_rejection() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://oauth2.googleapis.com/token":
            body = request.content.decode("utf-8")
            if "grant_type=refresh_token" in body:
                return httpx.Response(
                    400,
                    json={"error": "invalid_grant", "error_description": "Token has been expired."},
                )
            return httpx.Response(
                200,
                json={
                    "access_token": "ya29.bad-scope",
                    "refresh_token": "1//bad-scope",
                    "expires_in": 3600,
                    "scope": "https://www.googleapis.com/auth/gmail.modify",
                },
            )
        return httpx.Response(200, json={"emailAddress": "owner@gmail.com"})

    email_repo = InMemoryEmailRepository()
    oauth_settings = make_test_gmail_oauth_settings()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        real_oauth_client = HttpGmailOAuthClient(settings=oauth_settings, http_client=http_client)
        app = create_app(
            settings=make_test_settings(),
            llm_settings=make_test_llm_settings(),
            embedding_settings=make_test_embedding_settings(),
            gmail_oauth_settings=oauth_settings,
            db_health=FakeDatabaseHealthChecker(),
            news_repository=InMemoryNewsRepository(),
            email_repository=email_repo,
            gmail_oauth_client=real_oauth_client,
        )

        async with app.router.lifespan_context(app):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://localhost"
            ) as cli:
                await _login_owner(cli)
                start_resp = await cli.post("/api/v1/email/oauth/start")
                state = parse_qs(urlsplit(start_resp.json()["authorize_url"]).query)["state"][0]
                cb_resp = await cli.get(
                    f"/api/v1/email/oauth/callback?code=c&state={state}&format=json"
                )
                assert cb_resp.status_code == 400
                assert cb_resp.json()["code"] == "GMAIL_OAUTH_SCOPE_INVALID"

                # Also verify HttpGmailOAuthClient maps invalid_grant -> needs_reauth.
                secret_box = SecretBox("test-secret-key-at-least-32-bytes-long!!")
                expired_tokens = secret_box.encrypt_json(
                    {
                        "access_token": "ya29.old",
                        "refresh_token": "1//revoked",
                        "expires_at_iso": "2020-01-01T00:00:00+00:00",
                        "token_type": "Bearer",
                        "scope": GMAIL_READONLY_SCOPE,
                    }
                )
                await email_repo.upsert_connection(
                    owner_id=DEFAULT_TEST_OWNER_ID,
                    gmail_address="owner@gmail.com",
                    status="connected",
                    encrypted_tokens=expired_tokens,
                    scopes=GMAIL_READONLY_SCOPE,
                    last_error=None,
                )

                from app.core.actor import ActorContext
                from app.modules.email.errors import GmailReauthRequiredError

                email_service = app.state.container.email_service
                with pytest.raises(GmailReauthRequiredError):
                    await email_service.get_valid_access_token(
                        actor=ActorContext(
                            user_id=DEFAULT_TEST_OWNER_ID,
                            email="owner@omnibrief.local",
                            auth_mode="cookie",
                        )
                    )
                conn_resp = await cli.get("/api/v1/email/connection")
                assert conn_resp.status_code == 200
                assert conn_resp.json()["status"] == "needs_reauth"
