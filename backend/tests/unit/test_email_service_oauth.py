"""Unit tests for EmailService OAuth token encryption, invalid_grant handling, and PublicFacade."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from app.core.actor import ActorContext
from app.core.crypto import SecretBox
from app.modules.email.errors import GmailReauthRequiredError
from app.modules.email.ports import EmailSummaryRecord, OAuthTokenBundle
from app.modules.email.public import EmailPublicFacade
from app.modules.email.service import EmailService, _serialize_token_bundle
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeGmailOAuthClient,
    InMemoryEmailRepository,
    make_test_gmail_oauth_settings,
)


def _make_actor(owner_id: object = DEFAULT_TEST_OWNER_ID) -> ActorContext:
    return ActorContext(user_id=owner_id, email="owner@omnibrief.local", auth_mode="cookie")  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_oauth_tokens_encrypted_and_invalid_grant_preserves_data() -> None:
    repo = InMemoryEmailRepository()
    oauth_client = FakeGmailOAuthClient()
    secret_box = SecretBox("test-secret-key-at-least-32-bytes-long!!")
    service = EmailService(
        repository=repo,
        oauth_client=oauth_client,
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        secret_box=secret_box,
    )
    actor = _make_actor()

    auth_url, cookie_val = await service.start_oauth(actor=actor)
    state = parse_qs(urlsplit(auth_url).query)["state"][0]

    view = await service.handle_oauth_callback(
        actor=actor,
        code="auth-code-123",
        state=state,
        error=None,
        cookie_value=cookie_val,
    )
    assert view.status == "connected"
    assert view.gmail_address == "owner.inbox@gmail.com"

    stored = repo.connections[actor.user_id]
    assert stored.encrypted_tokens is not None
    assert stored.encrypted_tokens.startswith("v1:")
    assert "ya29.fake-access-1" not in stored.encrypted_tokens
    assert "1//fake-refresh-1" not in stored.encrypted_tokens

    # Seed a local email and simulate an expired access token whose refresh returns invalid_grant.
    email_id = uuid4()
    repo.emails[email_id] = EmailSummaryRecord(
        id=email_id,
        owner_id=actor.user_id,
        gmail_message_id="msg-1",
        thread_id="thread-1",
        from_name="Recruiter",
        from_email="recruiter@example.com",
        from_domain="example.com",
        subject="Interview invitation",
        snippet="Schedule your interview",
        body_clean="Schedule your interview this week.",
        received_at=datetime.now(UTC),
        is_read=False,
        tray="needs_reply",
        topic="career",
        urgency=5,
        is_handled=False,
    )
    expired_bundle = OAuthTokenBundle(
        access_token="ya29.expired",
        refresh_token="1//fake-refresh-1",
        expires_at_iso=(datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
        scope="https://www.googleapis.com/auth/gmail.readonly",
    )
    await repo.update_connection_status(
        owner_id=actor.user_id,
        status="connected",
        encrypted_tokens=secret_box.encrypt_json(_serialize_token_bundle(expired_bundle)),
        update_tokens=True,
    )
    oauth_client.fail_refresh_invalid_grant = True

    with pytest.raises(GmailReauthRequiredError):
        await service.get_valid_access_token(actor=actor)

    reauth_view = await service.get_connection_status(actor=actor)
    assert reauth_view.status == "needs_reauth"
    assert reauth_view.last_error is not None
    assert "Reconnect Gmail" in reauth_view.last_error
    # Local synced email rows remain untouched on invalid_grant.
    assert email_id in repo.emails


@pytest.mark.asyncio
async def test_email_public_facade_enforces_owner_scoping() -> None:
    repo = InMemoryEmailRepository()
    secret_box = SecretBox("test-secret-key-at-least-32-bytes-long!!")
    service = EmailService(
        repository=repo,
        oauth_client=FakeGmailOAuthClient(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        secret_box=secret_box,
    )
    facade = EmailPublicFacade(service)

    owner_actor = _make_actor(DEFAULT_TEST_OWNER_ID)
    other_actor = _make_actor(uuid4())
    now = datetime.now(UTC)

    owner_email_id = uuid4()
    other_email_id = uuid4()
    repo.emails[owner_email_id] = EmailSummaryRecord(
        id=owner_email_id,
        owner_id=owner_actor.user_id,
        gmail_message_id="msg-owner",
        thread_id="thread-shared",
        from_name="Prof",
        from_email="prof@university.edu",
        from_domain="university.edu",
        subject="Thesis review deadline",
        snippet="Submit draft by Friday",
        body_clean="Submit draft by Friday.",
        received_at=now,
        is_read=False,
        tray="needs_reply",
        topic="school",
        urgency=5,
        is_handled=False,
    )
    repo.emails[other_email_id] = EmailSummaryRecord(
        id=other_email_id,
        owner_id=other_actor.user_id,
        gmail_message_id="msg-other",
        thread_id="thread-shared",
        from_name="Other",
        from_email="other@example.com",
        from_domain="example.com",
        subject="Thesis secret",
        snippet="Not owner email",
        body_clean="Not owner email.",
        received_at=now,
        is_read=False,
        tray="updates",
        topic="general",
        urgency=1,
        is_handled=False,
    )

    found = await facade.search_emails(actor=owner_actor, query="thesis")
    assert [item.id for item in found] == [owner_email_id]

    thread = await facade.get_email_thread(actor=owner_actor, thread_id="thread-shared")
    assert thread is not None
    assert [msg.id for msg in thread.messages] == [owner_email_id]
