"""Unit tests for EmailService sync modes, 404 history fallback, locking, and token refresh."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.core.actor import ActorContext
from app.core.crypto import SecretBox
from app.modules.email.domain import GMAIL_READONLY_SCOPE
from app.modules.email.drainer import EmailTriageDrainer
from app.modules.email.errors import (
    EmailNotFoundError,
    GmailHistoryExpiredError,
    GmailReauthRequiredError,
    GmailUnauthorizedError,
)
from app.modules.email.ports import (
    EmailTriageInput,
    GmailHistoryPage,
    GmailMessageListPage,
    GmailProfile,
    OAuthTokenBundle,
    TriageResult,
    UpsertEmailData,
)
from app.modules.email.service import EmailService, EmailSyncConfig, _serialize_token_bundle
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeGmailOAuthClient,
    InMemoryEmailRepository,
    make_test_gmail_oauth_settings,
    make_test_settings,
)


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _make_actor(owner_id: object = DEFAULT_TEST_OWNER_ID) -> ActorContext:
    return ActorContext(user_id=owner_id, email="owner@omnibrief.local", auth_mode="cookie")  # type: ignore[arg-type]


class _FakeGmailClient:
    def __init__(self) -> None:
        self.profile = GmailProfile(email_address="owner.inbox@gmail.com", history_id="500")
        self.messages_by_query: dict[str, list[str]] = {}
        self.messages: dict[str, dict[str, object]] = {}
        self.sent_thread_ids: set[str] = set()
        self.history_pages: list[GmailHistoryPage] = []
        self.expire_history_404: bool = False
        self.fail_401_once: bool = False
        self.list_queries: list[str] = []
        self.delay_get_message_event: asyncio.Event | None = None
        self.get_message_started_event: asyncio.Event | None = None

    async def get_profile(self, *, access_token: str) -> GmailProfile:
        if self.fail_401_once:
            self.fail_401_once = False
            raise GmailUnauthorizedError("expired")
        _ = access_token
        return self.profile

    async def list_messages(
        self,
        *,
        access_token: str,
        query: str,
        max_results: int,
        page_token: str | None = None,
    ) -> GmailMessageListPage:
        _ = (access_token, page_token)
        self.list_queries.append(query)
        if query in self.messages_by_query:
            ids = self.messages_by_query[query]
        elif query.startswith("in:inbox before:"):
            ids = self.messages_by_query.get("older", [])
        else:
            ids = self.messages_by_query.get("in:inbox", [])
        return GmailMessageListPage(message_ids=tuple(ids[:max_results]), next_page_token=None)

    async def get_message(self, *, access_token: str, message_id: str) -> dict[str, object]:
        _ = access_token
        if self.get_message_started_event is not None:
            self.get_message_started_event.set()
        if self.delay_get_message_event is not None:
            await self.delay_get_message_event.wait()
        return self.messages[message_id]

    async def list_sent_thread_ids(
        self,
        *,
        access_token: str,
        target_thread_ids: Collection[str] | None = None,
        thread_ids: Collection[str] | None = None,
    ) -> set[str]:
        _ = access_token
        raw_targets = target_thread_ids if target_thread_ids is not None else thread_ids
        if raw_targets is None:
            return set(self.sent_thread_ids)
        return self.sent_thread_ids.intersection(set(raw_targets))

    async def list_history(
        self,
        *,
        access_token: str,
        start_history_id: str,
        page_token: str | None = None,
    ) -> GmailHistoryPage:
        _ = (access_token, start_history_id, page_token)
        if self.expire_history_404:
            raise GmailHistoryExpiredError("expired cursor")
        if self.history_pages:
            return self.history_pages[0]
        return GmailHistoryPage(added_message_ids=(), latest_history_id="500")


def _raw_msg(
    msg_id: str,
    thread_id: str,
    *,
    subject: str,
    sender: str,
    html_body: str,
    ts: datetime,
    unread: bool = True,
) -> dict[str, object]:
    return {
        "id": msg_id,
        "threadId": thread_id,
        "labelIds": ["INBOX", "UNREAD"] if unread else ["INBOX"],
        "internalDate": str(int(ts.timestamp() * 1000)),
        "payload": {
            "mimeType": "text/html",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
            ],
            "body": {"data": _b64url(html_body)},
        },
    }


async def _seed_connected_owner(
    repo: InMemoryEmailRepository,
    secret_box: SecretBox,
    owner_id: object = DEFAULT_TEST_OWNER_ID,
    *,
    expired_access: bool = False,
) -> None:
    delta = timedelta(minutes=-5) if expired_access else timedelta(hours=1)
    bundle = OAuthTokenBundle(
        access_token="ya29.valid",
        refresh_token="1//refresh",
        expires_at_iso=(datetime.now(UTC) + delta).isoformat(),
        scope=GMAIL_READONLY_SCOPE,
    )
    await repo.upsert_connection(
        owner_id=owner_id,  # type: ignore[arg-type]
        gmail_address="owner.inbox@gmail.com",
        status="connected",
        encrypted_tokens=secret_box.encrypt_json(_serialize_token_bundle(bundle)),
        scopes=GMAIL_READONLY_SCOPE,
        last_error=None,
    )


@pytest.mark.asyncio
async def test_sync_initial_new_with_404_fallback_and_older_modes() -> None:
    repo = InMemoryEmailRepository()
    oauth_client = FakeGmailOAuthClient()
    gmail_client = _FakeGmailClient()
    secret_box = SecretBox("test-secret-key-at-least-32-bytes-long!!")
    settings = make_test_settings(
        email_sync_limit=2,
        email_fetch_more_limit=2,
        email_snippet_max_chars=100,
    )
    service = EmailService(
        repository=repo,
        oauth_client=oauth_client,
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        secret_box=secret_box,
        gmail_client=gmail_client,
        sync_config=EmailSyncConfig(
            sync_limit=settings.email_sync_limit,
            fetch_more_limit=settings.email_fetch_more_limit,
            snippet_max_chars=settings.email_snippet_max_chars,
        ),
    )
    actor = _make_actor()
    await _seed_connected_owner(repo, secret_box)

    t1 = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
    t3 = datetime(2026, 12, 6, 11, 0, tzinfo=UTC)
    t_old = datetime(2026, 12, 5, 8, 0, tzinfo=UTC)

    gmail_client.messages = {
        "m1": _raw_msg(
            "m1",
            "t1",
            subject="Interview invite",
            sender="Alice <alice@company.com>",
            html_body="<script>alert(1)</script><p>Can we meet tomorrow?</p>",
            ts=t1,
        ),
        "m2": _raw_msg(
            "m2",
            "t2",
            subject="Receipt",
            sender="billing@vendor.com",
            html_body="<img src='https://tracker.invalid/px.gif'/><p>Paid $10.</p>",
            ts=t2,
            unread=False,
        ),
        "m3": _raw_msg(
            "m3",
            "t3",
            subject="New arrival",
            sender="Bob <bob@lab.edu>",
            html_body="<p>Paper draft ready.</p>",
            ts=t3,
        ),
        "m_old": _raw_msg(
            "m_old",
            "t_old",
            subject="Older message",
            sender="archive@news.org",
            html_body="<p>From yesterday.</p>",
            ts=t_old,
        ),
    }
    gmail_client.messages_by_query["in:inbox"] = ["m1", "m2"]
    gmail_client.sent_thread_ids = {"t1"}

    # 1. Initial sync
    res_init = await service.sync_emails(actor=actor, mode="initial")
    assert res_init.already_running is False
    assert res_init.run.status == "completed"
    assert res_init.run.trigger_type == "manual_initial"
    assert res_init.run.fetched_count == 2
    conn = await repo.get_connection(owner_id=actor.user_id)
    assert conn is not None and conn.last_history_id == "500"

    listed, total = await service.list_emails(actor=actor, limit=50, offset=0)
    assert total == 2
    assert [e.gmail_message_id for e in listed] == ["m1", "m2"]
    assert listed[0].is_reply_to_me is True
    assert listed[1].is_reply_to_me is False
    assert "alert(1)" not in listed[0].body_clean
    assert "tracker.invalid" not in listed[1].body_clean

    # 2. Incremental new sync via history.list
    gmail_client.history_pages = [
        GmailHistoryPage(added_message_ids=("m3",), latest_history_id="510")
    ]
    res_new = await service.sync_emails(actor=actor, mode="new")
    assert res_new.run.status == "completed"
    assert res_new.run.fetched_count == 1
    conn = await repo.get_connection(owner_id=actor.user_id)
    assert conn is not None and conn.last_history_id == "510"

    # 3. Incremental new sync when historyId returns 404 -> graceful fallback to recent inbox
    gmail_client.expire_history_404 = True
    gmail_client.profile = GmailProfile(email_address="owner.inbox@gmail.com", history_id="600")
    gmail_client.messages_by_query["in:inbox"] = ["m3", "m1"]
    res_fallback = await service.sync_emails(actor=actor, mode="new")
    assert res_fallback.run.status == "completed"
    conn = await repo.get_connection(owner_id=actor.user_id)
    assert conn is not None and conn.last_history_id == "600"

    # 4. Older sync queries `in:inbox before:<oldest_epoch>`
    gmail_client.messages_by_query["older"] = ["m_old"]
    res_older = await service.sync_emails(actor=actor, mode="older")
    assert res_older.run.status == "completed"
    assert res_older.run.trigger_type == "manual_older"
    assert any(q == f"in:inbox before:{int(t2.timestamp())}" for q in gmail_client.list_queries)
    all_emails, total_after_older = await service.list_emails(actor=actor, limit=50, offset=0)
    assert total_after_older == 4
    assert all_emails[-1].gmail_message_id == "m_old"

    # 5. Actor scoping on get_email_detail
    other_actor = _make_actor(uuid4())
    with pytest.raises(EmailNotFoundError):
        await service.get_email_detail(actor=other_actor, email_id=all_emails[0].id)


@pytest.mark.asyncio
async def test_sync_concurrent_lock_and_invalid_grant_marks_reauth() -> None:
    repo = InMemoryEmailRepository()
    oauth_client = FakeGmailOAuthClient()
    gmail_client = _FakeGmailClient()
    secret_box = SecretBox("test-secret-key-at-least-32-bytes-long!!")
    service = EmailService(
        repository=repo,
        oauth_client=oauth_client,
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        secret_box=secret_box,
        gmail_client=gmail_client,
    )
    actor = _make_actor()
    await _seed_connected_owner(repo, secret_box)

    gmail_client.messages = {
        "m1": _raw_msg(
            "m1",
            "t1",
            subject="Slow fetch",
            sender="a@b.com",
            html_body="<p>Hi</p>",
            ts=datetime.now(UTC),
        )
    }
    gmail_client.messages_by_query["in:inbox"] = ["m1"]
    gmail_client.delay_get_message_event = asyncio.Event()
    gmail_client.get_message_started_event = asyncio.Event()

    task1 = asyncio.create_task(service.sync_emails(actor=actor, mode="initial"))
    await gmail_client.get_message_started_event.wait()

    res2 = await service.sync_emails(actor=actor, mode="new")
    assert res2.already_running is True
    assert res2.run.status == "running"

    gmail_client.delay_get_message_event.set()
    res1 = await task1
    assert res1.already_running is False
    assert res1.run.status == "completed"

    # Simulate 401 followed by invalid_grant refresh failure -> needs_reauth + failed run.
    gmail_client.fail_401_once = True
    oauth_client.fail_refresh_invalid_grant = True
    with pytest.raises(GmailReauthRequiredError):
        await service.sync_emails(actor=actor, mode="initial")

    view = await service.get_connection_status(actor=actor)
    assert view.status == "needs_reauth"
    latest_run = await service.get_latest_sync_run(actor=actor)
    assert latest_run is not None
    assert latest_run.status == "failed"
    assert len(repo.emails) == 1


@pytest.mark.asyncio
async def test_disconnect_with_purge_stops_active_drainer_before_purging() -> None:
    repo = InMemoryEmailRepository()
    oauth_client = FakeGmailOAuthClient()
    secret_box = SecretBox("test-secret-key-at-least-32-bytes-long!!")
    actor = _make_actor()
    await _seed_connected_owner(repo, secret_box, owner_id=actor.user_id)

    now = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
    await repo.upsert_emails(
        owner_id=actor.user_id,
        emails=[
            UpsertEmailData(
                gmail_message_id="race-msg-1",
                thread_id="race-th-1",
                from_name="Sender",
                from_email="sender@example.com",
                from_domain="example.com",
                subject="Pending email",
                snippet="Body",
                body_clean="Body",
                received_at=now,
                has_unsubscribe=False,
                is_reply_to_me=False,
                gmail_is_unread=True,
                synced_at=now,
            )
        ],
    )

    classify_started = asyncio.Event()
    allow_classify_finish = asyncio.Event()

    class _BlockingClassifier:
        @property
        def is_configured(self) -> bool:
            return True

        async def classify(self, email: EmailTriageInput) -> TriageResult:
            _ = email
            classify_started.set()
            await allow_classify_finish.wait()
            return TriageResult(
                tray="updates",
                tray_probs={"updates": 1.0},
                topic="general",
                urgency=2,
                is_personal=0.1,
                low_confidence=False,
                is_calibrated=True,
                model="typesafe-ai/jev",
                provider="jev",
                input_tokens=100,
            )

    drainer = EmailTriageDrainer(
        repository=repo,
        classifier=_BlockingClassifier(),
        burst_size=5,
        concurrency=1,
        interval_seconds=310.0,
    )
    service = EmailService(
        repository=repo,
        oauth_client=oauth_client,
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        secret_box=secret_box,
        drainer=drainer,
    )

    await service.start_triage(actor=actor)
    await classify_started.wait()
    assert drainer.has_active_tasks

    view = await service.disconnect(actor=actor, purge_data=True)
    assert view.status == "disconnected"
    assert not drainer.has_active_tasks
    assert oauth_client.revoked_tokens == ["1//refresh"]
    assert [e for e in repo.emails.values() if e.owner_id == actor.user_id] == []
    assert await repo.get_triage_state(owner_id=actor.user_id) is None
