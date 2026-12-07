"""Unit tests for EmailService OAuth token encryption, invalid_grant handling, and PublicFacade."""

from __future__ import annotations

import asyncio
from dataclasses import is_dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest

from app.bootstrap import build_container, get_email_facade
from app.core.actor import ActorContext
from app.core.crypto import SecretBox
from app.modules.email.errors import GmailReauthRequiredError
from app.modules.email.ports import EmailSummaryRecord, OAuthRefreshResult, OAuthTokenBundle
from app.modules.email.public import EmailPublicFacade, EmailSummaryDTO, EmailThreadDTO
from app.modules.email.service import EmailService, _serialize_token_bundle
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    FakeEmailClassifier,
    FakeGmailClient,
    FakeGmailOAuthClient,
    InMemoryEmailRepository,
    InMemoryNewsRepository,
    make_test_email_settings,
    make_test_embedding_settings,
    make_test_gmail_oauth_settings,
    make_test_jev_settings,
    make_test_llm_settings,
    make_test_settings,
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
    assert isinstance(found[0], EmailSummaryDTO)
    assert is_dataclass(found[0])

    thread = await facade.get_email_thread(actor=owner_actor, thread_id="thread-shared")
    assert thread is not None
    assert isinstance(thread, EmailThreadDTO)
    assert [msg.id for msg in thread.messages] == [owner_email_id]
    assert await facade.get_email_thread(actor=owner_actor, thread_id="   ") is None
    assert await facade.get_email_thread(actor=other_actor, thread_id="thread-missing") is None


@pytest.mark.asyncio
async def test_email_public_facade_chronological_thread_limit_10_and_bootstrap_wiring() -> None:
    repo = InMemoryEmailRepository()
    secret_box = SecretBox("test-secret-key-at-least-32-bytes-long!!")
    service = EmailService(
        repository=repo,
        oauth_client=FakeGmailOAuthClient(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        secret_box=secret_box,
    )
    facade = EmailPublicFacade(service)
    actor = _make_actor(DEFAULT_TEST_OWNER_ID)
    base_ts = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)

    # Seed 12 matching emails to verify default limit=10 and chronological thread ordering.
    for idx in range(12):
        eid = uuid4()
        repo.emails[eid] = EmailSummaryRecord(
            id=eid,
            owner_id=actor.user_id,
            gmail_message_id=f"msg-{idx}",
            thread_id="thread-chron" if idx in (1, 5, 9) else f"thread-{idx}",
            from_name="Sender",
            from_email="sender@example.com",
            from_domain="example.com",
            subject=f"Batch item {idx}",
            snippet="Batch snippet",
            body_clean="Batch body",
            received_at=base_ts + timedelta(minutes=idx),
            is_read=False,
            tray="updates",
            topic="general",
            urgency=2,
            is_handled=False,
            is_personal=0.75,
            is_reply_to_me=(idx == 5),
        )

    default_results = await facade.search_emails(actor=actor, query="Batch item")
    assert len(default_results) == 10
    assert default_results[0].is_personal == pytest.approx(0.75)

    thread = await facade.get_email_thread(actor=actor, thread_id="thread-chron")
    assert thread is not None
    assert [msg.gmail_message_id for msg in thread.messages] == ["msg-1", "msg-5", "msg-9"]
    assert thread.messages[1].is_reply_to_me is True

    container = build_container(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        news_fetchers={},
        email_repository=repo,
        gmail_oauth_client=FakeGmailOAuthClient(),
        gmail_client=FakeGmailClient(),
        email_classifier=FakeEmailClassifier(),
    )

    class _DummyState:
        pass

    class _DummyApp:
        def __init__(self, c: object) -> None:
            self.state = _DummyState()
            self.state.container = c  # type: ignore[attr-defined]

    class _DummyRequest:
        def __init__(self, c: object) -> None:
            self.app = _DummyApp(c)

    resolved_facade = get_email_facade(_DummyRequest(container))  # type: ignore[arg-type]
    assert resolved_facade is container.email_facade


@pytest.mark.asyncio
async def test_concurrent_get_valid_access_token_executes_single_refresh() -> None:
    repo = InMemoryEmailRepository()
    refresh_started = asyncio.Event()
    release_refresh = asyncio.Event()

    class _SlowRefreshOAuthClient(FakeGmailOAuthClient):
        async def refresh_access_token(self, *, refresh_token: str) -> OAuthRefreshResult:
            refresh_started.set()
            await release_refresh.wait()
            return await super().refresh_access_token(refresh_token=refresh_token)

    oauth_client = _SlowRefreshOAuthClient()
    secret_box = SecretBox("test-secret-key-at-least-32-bytes-long!!")
    service = EmailService(
        repository=repo,
        oauth_client=oauth_client,
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        secret_box=secret_box,
    )
    actor = _make_actor()
    expired_bundle = OAuthTokenBundle(
        access_token="ya29.expired",
        refresh_token="1//fake-refresh-1",
        expires_at_iso=(datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
        scope="https://www.googleapis.com/auth/gmail.readonly",
    )
    await repo.upsert_connection(
        owner_id=actor.user_id,
        gmail_address="owner.inbox@gmail.com",
        status="connected",
        encrypted_tokens=secret_box.encrypt_json(_serialize_token_bundle(expired_bundle)),
        scopes=expired_bundle.scope,
        last_error=None,
    )

    t1 = asyncio.create_task(service.get_valid_access_token(actor=actor))
    t2 = asyncio.create_task(service.get_valid_access_token(actor=actor))
    await refresh_started.wait()
    await asyncio.sleep(0)
    release_refresh.set()

    tok1, tok2 = await asyncio.gather(t1, t2)
    assert tok1 == "ya29.refreshed-access-token"
    assert tok2 == "ya29.refreshed-access-token"
    assert len(oauth_client.refreshed_tokens) == 1
