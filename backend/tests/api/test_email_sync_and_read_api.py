"""HTTP API tests for Gmail sync modes, concurrent lock, and Email read endpoints."""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.modules.email.ports import GmailHistoryPage, GmailProfile
from tests.conftest import (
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


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


async def _login_and_connect(cli: AsyncClient) -> None:
    login_resp = await cli.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert login_resp.status_code == 200
    start_resp = await cli.post("/api/v1/email/oauth/start")
    assert start_resp.status_code == 200
    state = parse_qs(urlsplit(start_resp.json()["authorize_url"]).query)["state"][0]
    cb_resp = await cli.get(f"/api/v1/email/oauth/callback?code=api-code&state={state}&format=json")
    assert cb_resp.status_code == 200
    assert cb_resp.json()["status"] == "connected"


def _gmail_msg(
    msg_id: str,
    thread_id: str,
    *,
    subject: str,
    sender: str,
    body_html: str,
    ts: datetime,
) -> dict[str, object]:
    return {
        "id": msg_id,
        "threadId": thread_id,
        "labelIds": ["INBOX", "UNREAD"],
        "internalDate": str(int(ts.timestamp() * 1000)),
        "payload": {
            "mimeType": "text/html",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
            ],
            "body": {"data": _b64url(body_html)},
        },
    }


@pytest.mark.asyncio
async def test_email_sync_and_read_endpoints_require_auth_401() -> None:
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        gmail_oauth_client=FakeGmailOAuthClient(),
        gmail_client=FakeGmailClient(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            for method, path in (
                ("POST", "/api/v1/email/sync"),
                ("GET", "/api/v1/email/sync/latest"),
                ("GET", "/api/v1/email/emails"),
                ("GET", f"/api/v1/email/emails/{uuid4()}"),
            ):
                resp = await cli.request(method, path)
                assert resp.status_code == 401
                assert resp.headers["content-type"].startswith("application/problem+json")
                assert resp.json()["code"] == "AUTH_REQUIRED"


@pytest.mark.asyncio
async def test_email_sync_modes_pagination_sanitization_and_404() -> None:
    email_repo = InMemoryEmailRepository()
    gmail_client = FakeGmailClient()
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    gmail_client.profile = GmailProfile(email_address="owner.inbox@gmail.com", history_id="900")
    gmail_client.messages = {
        "m-new-1": _gmail_msg(
            "m-new-1",
            "t-new-1",
            subject="Urgent Interview",
            sender="HR <hr@acme.com>",
            body_html="<script>alert(1)</script><p>Please reply with your availability.</p>",
            ts=now - timedelta(minutes=10),
        ),
        "m-new-2": _gmail_msg(
            "m-new-2",
            "t-new-2",
            subject="Newsletter",
            sender="news@digest.io",
            body_html="<img src='https://tracker.invalid/px.gif'/><p>Top AI stories.</p>",
            ts=now - timedelta(minutes=20),
        ),
        "m-inc-3": _gmail_msg(
            "m-inc-3",
            "t-inc-3",
            subject="Follow-up",
            sender="Mentor <mentor@uni.edu>",
            body_html="<p>New message via history.</p>",
            ts=now - timedelta(minutes=2),
        ),
        "m-old-4": _gmail_msg(
            "m-old-4",
            "t-old-4",
            subject="Older Archive",
            sender="bank@alerts.com",
            body_html="<p>Statement ready.</p>",
            ts=now - timedelta(days=2),
        ),
    }
    gmail_client.inbox_message_ids = ["m-new-1", "m-new-2"]
    gmail_client.new_history_message_ids = ["m-inc-3"]
    gmail_client.new_history_id = "905"
    gmail_client.older_message_ids = ["m-old-4"]
    gmail_client.sent_thread_ids = {"t-new-1"}

    app = create_app(
        settings=make_test_settings(email_sync_limit=2, email_fetch_more_limit=100),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=email_repo,
        gmail_oauth_client=FakeGmailOAuthClient(),
        gmail_client=gmail_client,
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        email_classifier=FakeEmailClassifier(is_configured=False),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await cli.post(
                "/api/v1/auth/login",
                json={
                    "email": "owner@omnibrief.local",
                    "password": "correct-horse-battery-staple",
                },
            )

            # Disconnected sync returns 409.
            disconnected_sync = await cli.post("/api/v1/email/sync", json={"mode": "initial"})
            assert disconnected_sync.status_code == 409
            assert disconnected_sync.json()["code"] == "GMAIL_NOT_CONNECTED"

            # Connect via OAuth flow.
            await _login_and_connect(cli)

            # 1. Initial sync
            init_resp = await cli.post("/api/v1/email/sync", json={"mode": "initial"})
            assert init_resp.status_code == 200
            init_json = init_resp.json()
            assert init_json["already_running"] is False
            assert init_json["run"]["status"] == "completed"
            assert init_json["run"]["trigger_type"] == "manual_initial"
            assert init_json["run"]["fetched_count"] == 2

            # 2. Incremental new sync
            new_resp = await cli.post("/api/v1/email/sync", json={"mode": "new"})
            assert new_resp.status_code == 200
            assert new_resp.json()["run"]["fetched_count"] == 1

            # 3. Older sync
            older_resp = await cli.post("/api/v1/email/sync", json={"mode": "older"})
            assert older_resp.status_code == 200
            assert older_resp.json()["run"]["trigger_type"] == "manual_older"
            assert older_resp.json()["run"]["fetched_count"] == 1

            # 4. List emails ordered newest first + bounded pagination validation
            bad_limit = await cli.get("/api/v1/email/emails?limit=101")
            assert bad_limit.status_code == 422

            page1 = await cli.get("/api/v1/email/emails?limit=2&offset=0")
            assert page1.status_code == 200
            p1_json = page1.json()
            assert p1_json["total"] == 4
            assert [e["gmail_message_id"] for e in p1_json["emails"]] == ["m-inc-3", "m-new-1"]
            assert p1_json["emails"][1]["is_reply_to_me"] is True

            # 5. Detail endpoint returns sanitized plain text & 404 when missing
            detail_id = p1_json["emails"][1]["id"]
            detail_resp = await cli.get(f"/api/v1/email/emails/{detail_id}")
            assert detail_resp.status_code == 200
            detail_json = detail_resp.json()
            assert "alert(1)" not in detail_json["body_clean"]
            assert "Please reply with your availability." in detail_json["body_clean"]

            missing_resp = await cli.get(f"/api/v1/email/emails/{uuid4()}")
            assert missing_resp.status_code == 404
            assert missing_resp.json()["code"] == "EMAIL_NOT_FOUND"


@pytest.mark.asyncio
async def test_email_sync_background_and_concurrent_lock() -> None:
    email_repo = InMemoryEmailRepository()
    gmail_client = FakeGmailClient()
    gate = asyncio.Event()
    started = asyncio.Event()

    class _SlowGmailClient(FakeGmailClient):
        async def get_message(self, *, access_token: str, message_id: str) -> dict[str, object]:
            started.set()
            await gate.wait()
            return await super().get_message(access_token=access_token, message_id=message_id)

        async def list_history(
            self,
            *,
            access_token: str,
            start_history_id: str,
            page_token: str | None = None,
        ) -> GmailHistoryPage:
            _ = (access_token, start_history_id, page_token)
            return GmailHistoryPage(added_message_ids=(), latest_history_id="100")

    slow_client = _SlowGmailClient()
    slow_client.inbox_message_ids = ["m1"]
    slow_client.messages = {
        "m1": _gmail_msg(
            "m1",
            "t1",
            subject="Hello",
            sender="a@example.com",
            body_html="<p>Body</p>",
            ts=datetime.now(UTC),
        )
    }
    _ = gmail_client

    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=email_repo,
        gmail_oauth_client=FakeGmailOAuthClient(),
        gmail_client=slow_client,
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        email_classifier=FakeEmailClassifier(is_configured=False),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_and_connect(cli)

            first = await cli.post(
                "/api/v1/email/sync",
                json={"mode": "initial", "background": True},
            )
            assert first.status_code == 200
            assert first.json()["already_running"] is False
            assert first.json()["run"]["status"] == "running"

            await started.wait()

            second = await cli.post(
                "/api/v1/email/sync",
                json={"mode": "new", "background": False},
            )
            assert second.status_code == 200
            assert second.json()["already_running"] is True
            assert second.json()["run"]["id"] == first.json()["run"]["id"]

            gate.set()
            for _ in range(20):
                latest = await cli.get("/api/v1/email/sync/latest")
                if latest.json()["run"]["status"] == "completed":
                    break
                await asyncio.sleep(0.01)
            assert latest.json()["run"]["status"] == "completed"
