"""HTTP API tests for Email triage start, stats, auto-kick after sync, and 429 cooldown."""

from __future__ import annotations

import asyncio
import base64
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import parse_qs, urlsplit

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.modules.email.errors import ClassifierRateLimitError
from app.modules.email.ports import EmailTriageInput, GmailProfile, TriageResult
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


def _gmail_msg(
    msg_id: str,
    thread_id: str,
    *,
    subject: str,
    sender: str,
    body_text: str,
    ts: datetime,
    has_unsubscribe: bool = False,
) -> dict[str, object]:
    headers = [
        {"name": "From", "value": sender},
        {"name": "Subject", "value": subject},
    ]
    if has_unsubscribe:
        headers.append({"name": "List-Unsubscribe", "value": "<mailto:unsub@example.com>"})
    return {
        "id": msg_id,
        "threadId": thread_id,
        "labelIds": ["INBOX", "UNREAD"],
        "internalDate": str(int(ts.timestamp() * 1000)),
        "payload": {
            "mimeType": "text/plain",
            "headers": headers,
            "body": {"data": _b64url(body_text)},
        },
    }


@pytest.mark.asyncio
async def test_email_triage_and_stats_require_auth_401() -> None:
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        gmail_oauth_client=FakeGmailOAuthClient(),
        gmail_client=FakeGmailClient(),
        email_classifier=FakeEmailClassifier(is_configured=False),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            for method, path in (
                ("POST", "/api/v1/email/triage/start"),
                ("POST", "/api/v1/email/triage/reset"),
                ("GET", "/api/v1/email/stats"),
            ):
                resp = await cli.request(method, path)
                assert resp.status_code == 401
                assert resp.headers["content-type"].startswith("application/problem+json")
                assert resp.json()["code"] == "AUTH_REQUIRED"


@pytest.mark.asyncio
async def test_triage_start_unconfigured_returns_503() -> None:
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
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
            await _login_and_connect(cli)
            resp = await cli.post("/api/v1/email/triage/start")
            assert resp.status_code == 503
            assert resp.json()["code"] == "EMAIL_CLASSIFIER_NOT_CONFIGURED"


@pytest.mark.asyncio
async def test_sync_autokicks_drainer_stats_and_emails_classification_summary() -> None:
    email_repo = InMemoryEmailRepository()
    gmail_client = FakeGmailClient()
    classifier = FakeEmailClassifier()
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    gmail_client.profile = GmailProfile(email_address="owner.inbox@gmail.com", history_id="900")
    gmail_client.inbox_message_ids = ["m1", "m2"]
    gmail_client.messages = {
        "m1": _gmail_msg(
            "m1",
            "t1",
            subject="Staff Engineer Interview Loop",
            sender="Recruiter <hr@acme.ai>",
            body_text="Are you free Thursday?",
            ts=now - timedelta(minutes=5),
        ),
        "m2": _gmail_msg(
            "m2",
            "t2",
            subject="Weekly AI Digest",
            sender="Digest <digest@news.io>",
            body_text="Top stories",
            ts=now - timedelta(minutes=20),
            has_unsubscribe=True,
        ),
    }

    app = create_app(
        settings=make_test_settings(
            email_drain_burst=5,
            email_drain_interval_seconds=5,
            email_drain_concurrency=1,
        ),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=email_repo,
        gmail_oauth_client=FakeGmailOAuthClient(),
        gmail_client=gmail_client,
        email_classifier=classifier,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_and_connect(cli)

            # Empty stats initially.
            initial_stats = await cli.get("/api/v1/email/stats")
            assert initial_stats.status_code == 200
            init_data = initial_stats.json()
            assert init_data["pending"] == 0
            assert init_data["classified"] == 0
            assert init_data["agreement"] is None
            assert init_data["triage"]["active"] is False

            # Sync emails -> auto-kicks drainer.
            sync_resp = await cli.post("/api/v1/email/sync", json={"mode": "initial"})
            assert sync_resp.status_code == 200
            assert sync_resp.json()["run"]["status"] == "completed"

            drainer = app.state.container.email_drainer
            assert drainer is not None
            await drainer.wait_for_owner(DEFAULT_TEST_OWNER_ID)

            stats_resp = await cli.get("/api/v1/email/stats")
            assert stats_resp.status_code == 200
            stats = stats_resp.json()
            assert stats["needs_reply"] == 1
            assert stats["promotional"] == 1
            assert stats["updates"] == 0
            assert stats["pending"] == 0
            assert stats["classified"] == 2
            assert stats["corrected"] == 0
            assert stats["agreement"] == 1.0
            assert stats["total_input_tokens"] == 550
            assert stats["estimated_usd"] > 0.0
            assert stats["latest_sync_run"]["status"] == "completed"
            assert stats["triage"]["active"] is False
            assert stats["triage"]["run_classified"] == 2
            assert stats["triage"]["run_total"] == 2

            # GET /emails includes classification summary fields.
            list_resp = await cli.get("/api/v1/email/emails?limit=10&offset=0")
            assert list_resp.status_code == 200
            rows = list_resp.json()["emails"]
            assert len(rows) == 2
            assert rows[0]["tray"] == "needs_reply"
            assert rows[0]["topic"] == "career"
            assert rows[0]["urgency"] == 5
            assert rows[0]["is_personal"] == pytest.approx(0.9)
            assert rows[0]["low_confidence"] is False
            assert rows[0]["is_calibrated"] is True
            assert rows[0]["tray_probs"]["needs_reply"] == pytest.approx(0.82)


@pytest.mark.asyncio
async def test_triage_start_and_429_rate_limit_cooldown_status() -> None:
    email_repo = InMemoryEmailRepository()
    gmail_client = FakeGmailClient()
    rate_limit_once = {"flag": True}

    class _RateLimitingClassifier:
        @property
        def is_configured(self) -> bool:
            return True

        async def classify(self, email: EmailTriageInput) -> TriageResult:
            _ = email
            if rate_limit_once["flag"]:
                rate_limit_once["flag"] = False
                raise ClassifierRateLimitError("Rate limited by Jev", retry_after_seconds=120.0)
            return TriageResult(
                tray="updates",
                tray_probs={"updates": 0.9, "needs_reply": 0.1},
                topic="general",
                urgency=2,
                is_personal=0.1,
                low_confidence=False,
                is_calibrated=True,
                model="typesafe-ai/jev",
                provider="jev",
                input_tokens=200,
            )

    app = create_app(
        settings=make_test_settings(
            email_drain_burst=5,
            email_drain_interval_seconds=310,
            email_drain_concurrency=1,
        ),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=email_repo,
        gmail_oauth_client=FakeGmailOAuthClient(),
        gmail_client=gmail_client,
        email_classifier=_RateLimitingClassifier(),
    )

    from app.modules.email.ports import UpsertEmailData

    await email_repo.upsert_emails(
        owner_id=DEFAULT_TEST_OWNER_ID,
        emails=[
            UpsertEmailData(
                gmail_message_id="rl-1",
                thread_id="rl-t1",
                from_name="Sender",
                from_email="s@example.com",
                from_domain="example.com",
                subject="Notice",
                snippet="Info",
                body_clean="Info",
                received_at=datetime.now(UTC),
                has_unsubscribe=False,
                is_reply_to_me=False,
                gmail_is_unread=True,
                synced_at=datetime.now(UTC),
            )
        ],
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_and_connect(cli)

            start_resp = await cli.post("/api/v1/email/triage/start")
            assert start_resp.status_code == 200
            assert start_resp.json()["active"] is True

            # Wait briefly until drainer records 429 cooldown state.
            rate_limited_seen = False
            for _ in range(40):
                stats_resp = await cli.get("/api/v1/email/stats")
                triage = stats_resp.json()["triage"]
                if triage["rate_limited"]:
                    rate_limited_seen = True
                    assert triage["next_retry_at"] is not None
                    break
                await asyncio.sleep(0.01)
            assert rate_limited_seen is True

            # Explicit POST /triage/start wakes cooldown early and finishes classifying.
            wake_resp = await cli.post("/api/v1/email/triage/start")
            assert wake_resp.status_code == 200

            drainer = app.state.container.email_drainer
            assert drainer is not None
            await drainer.wait_for_owner(DEFAULT_TEST_OWNER_ID)

            final_stats = (await cli.get("/api/v1/email/stats")).json()
            assert final_stats["pending"] == 0
            assert final_stats["classified"] == 1
            assert final_stats["triage"]["active"] is False
            assert final_stats["triage"]["rate_limited"] is False


@pytest.mark.asyncio
async def test_triage_reset_clears_classifications_and_corrections() -> None:
    email_repo = InMemoryEmailRepository()
    gmail_client = FakeGmailClient()
    classifier = FakeEmailClassifier()
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    gmail_client.profile = GmailProfile(email_address="owner.inbox@gmail.com", history_id="950")
    gmail_client.inbox_message_ids = ["m1", "m2"]
    gmail_client.messages = {
        "m1": _gmail_msg(
            "m1",
            "t1",
            subject="Staff Engineer Interview Loop",
            sender="Recruiter <hr@acme.ai>",
            body_text="Are you free Thursday?",
            ts=now - timedelta(minutes=5),
        ),
        "m2": _gmail_msg(
            "m2",
            "t2",
            subject="Weekly AI Digest",
            sender="Digest <digest@news.io>",
            body_text="Top stories",
            ts=now - timedelta(minutes=20),
            has_unsubscribe=True,
        ),
    }

    app = create_app(
        settings=make_test_settings(
            email_drain_burst=5,
            email_drain_interval_seconds=5,
            email_drain_concurrency=1,
        ),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=email_repo,
        gmail_oauth_client=FakeGmailOAuthClient(),
        gmail_client=gmail_client,
        email_classifier=classifier,
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_and_connect(cli)
            sync_resp = await cli.post("/api/v1/email/sync", json={"mode": "initial"})
            assert sync_resp.status_code == 200

            drainer = app.state.container.email_drainer
            assert drainer is not None
            await drainer.wait_for_owner(DEFAULT_TEST_OWNER_ID)

            listed = (await cli.get("/api/v1/email/emails?limit=10&offset=0")).json()["emails"]
            by_msg_id = {row["gmail_message_id"]: row["id"] for row in listed}
            m1_id = by_msg_id["m1"]
            m2_id = by_msg_id["m2"]

            assert (
                await cli.post(f"/api/v1/email/emails/{m1_id}/read", json={"is_read": True})
            ).status_code == 200
            assert (
                await cli.post(
                    f"/api/v1/email/emails/{m1_id}/feedback",
                    json={"kind": "handled", "value": None},
                )
            ).status_code == 200
            assert (
                await cli.post(
                    f"/api/v1/email/emails/{m2_id}/feedback",
                    json={"kind": "corrected_tray", "value": "needs_reply"},
                )
            ).status_code == 200

            reset_resp = await cli.post("/api/v1/email/triage/reset")
            assert reset_resp.status_code == 200
            reset_body = reset_resp.json()
            assert reset_body["cleared_classifications"] == 2
            assert reset_body["cleared_corrections"] == 1
            assert reset_body["pending_emails"] == 2
            assert reset_body["triage"]["active"] is False
            assert reset_body["triage"]["rate_limited"] is False
            assert reset_body["triage"]["run_classified"] == 0
            assert reset_body["triage"]["run_total"] == 0
            assert reset_body["triage"]["run_input_tokens"] == 0

            conn_resp = await cli.get("/api/v1/email/connection")
            assert conn_resp.status_code == 200
            assert conn_resp.json()["status"] == "connected"

            stats_after = (await cli.get("/api/v1/email/stats")).json()
            assert stats_after["pending"] == 2
            assert stats_after["classified"] == 0
            assert stats_after["corrected"] == 0
            assert stats_after["agreement"] is None
            assert stats_after["done"] == 1
            assert stats_after["total_input_tokens"] == 0
            assert stats_after["estimated_usd"] == 0.0

            emails_after = (
                await cli.get("/api/v1/email/emails?include_handled=true&limit=10&offset=0")
            ).json()["emails"]
            assert len(emails_after) == 2
            by_id_after = {row["id"]: row for row in emails_after}
            assert by_id_after[m1_id]["is_read"] is True
            assert by_id_after[m1_id]["is_handled"] is True
            assert by_id_after[m1_id]["tray"] is None
            assert by_id_after[m2_id]["tray"] is None
            assert by_id_after[m2_id]["predicted_tray"] is None
            assert by_id_after[m2_id]["corrected_tray"] is None
            assert by_id_after[m2_id]["topic"] is None

            # Re-running triage classifies all preserved emails cleanly from scratch.
            restart_resp = await cli.post("/api/v1/email/triage/start")
            assert restart_resp.status_code == 200
            await drainer.wait_for_owner(DEFAULT_TEST_OWNER_ID)

            retriaged_stats = (await cli.get("/api/v1/email/stats")).json()
            assert retriaged_stats["pending"] == 0
            assert retriaged_stats["classified"] == 2
            assert retriaged_stats["corrected"] == 0
            assert retriaged_stats["agreement"] == 1.0
            assert retriaged_stats["done"] == 1


@pytest.mark.asyncio
async def test_triage_reset_stops_active_drainer_before_clearing_state() -> None:
    email_repo = InMemoryEmailRepository()
    gmail_client = FakeGmailClient()
    started = asyncio.Event()

    class _SlowClassifier:
        @property
        def is_configured(self) -> bool:
            return True

        async def classify(self, email: EmailTriageInput) -> TriageResult:
            _ = email
            started.set()
            await asyncio.sleep(10.0)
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

    from app.modules.email.ports import UpsertEmailData

    await email_repo.upsert_emails(
        owner_id=DEFAULT_TEST_OWNER_ID,
        emails=[
            UpsertEmailData(
                gmail_message_id="inflight-1",
                thread_id="inflight-t1",
                from_name="Sender",
                from_email="s@example.com",
                from_domain="example.com",
                subject="Notice",
                snippet="Info",
                body_clean="Info",
                received_at=datetime.now(UTC),
                has_unsubscribe=False,
                is_reply_to_me=False,
                gmail_is_unread=True,
                synced_at=datetime.now(UTC),
            )
        ],
    )

    app = create_app(
        settings=make_test_settings(
            email_drain_burst=5,
            email_drain_interval_seconds=300,
            email_drain_concurrency=1,
        ),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=email_repo,
        gmail_oauth_client=FakeGmailOAuthClient(),
        gmail_client=gmail_client,
        email_classifier=_SlowClassifier(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_and_connect(cli)
            start_resp = await cli.post("/api/v1/email/triage/start")
            assert start_resp.status_code == 200
            await asyncio.wait_for(started.wait(), timeout=2.0)

            drainer = app.state.container.email_drainer
            assert drainer is not None
            assert drainer.has_active_tasks is True

            reset_resp = await cli.post("/api/v1/email/triage/reset")
            assert reset_resp.status_code == 200
            assert drainer.has_active_tasks is False
            assert reset_resp.json()["pending_emails"] == 1
            assert reset_resp.json()["triage"]["active"] is False

            await asyncio.sleep(0.02)
            stats = (await cli.get("/api/v1/email/stats")).json()
            assert stats["classified"] == 0
            assert stats["pending"] == 1
            assert stats["triage"]["active"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_mode", "jev_key", "llm_key", "expected_provider"),
    [
        ("auto", "test-jev-key", "test-llm-key", "jev"),
        ("auto", None, "test-llm-key", "llm"),
        ("llm", "test-jev-key", "test-llm-key", "llm"),
        ("auto", None, None, None),
    ],
)
async def test_email_stats_reports_active_provider(
    provider_mode: Literal["auto", "jev", "llm"],
    jev_key: str | None,
    llm_key: str | None,
    expected_provider: str | None,
) -> None:
    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(api_key=llm_key),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=jev_key),
        email_settings=make_test_email_settings(classifier_provider=provider_mode),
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
            await _login_and_connect(cli)
            resp = await cli.get("/api/v1/email/stats")
            assert resp.status_code == 200
            assert resp.json()["active_provider"] == expected_provider
