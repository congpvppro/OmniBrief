"""HTTP API tests for Email read state, feedback, tray filters, and mark-all-handled."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import create_app
from app.modules.email.ports import TriageResult, UpsertEmailData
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


async def _login_owner(cli: AsyncClient) -> None:
    resp = await cli.post(
        "/api/v1/auth/login",
        json={"email": "owner@omnibrief.local", "password": "correct-horse-battery-staple"},
    )
    assert resp.status_code == 200


async def _connect_gmail(cli: AsyncClient) -> None:
    start_resp = await cli.post("/api/v1/email/oauth/start")
    assert start_resp.status_code == 200
    state = parse_qs(urlsplit(start_resp.json()["authorize_url"]).query)["state"][0]
    cb_resp = await cli.get(f"/api/v1/email/oauth/callback?code=t4-code&state={state}&format=json")
    assert cb_resp.status_code == 200


async def _seed_triage_board(repo: InMemoryEmailRepository) -> dict[str, UUID]:
    now = datetime(2026, 12, 6, 15, 0, tzinfo=UTC)
    specs = [
        (
            "m-nr-u2",
            "Interview Followup Older",
            "career",
            "needs_reply",
            2,
            now - timedelta(minutes=1),
        ),
        ("m-nr-u4", "Thesis Checkpoint", "school", "needs_reply", 4, now - timedelta(minutes=20)),
        (
            "m-nr-u5",
            "Staff Interview Slot",
            "career",
            "needs_reply",
            5,
            now - timedelta(minutes=30),
        ),
        ("m-upd", "Bank Statement", "finance", "updates", 2, now - timedelta(minutes=5)),
        ("m-promo", "Weekly Digest", "general", "promotional", 1, now - timedelta(minutes=10)),
        ("m-sales", "Cold Vendor Pitch", "general", "sales", 1, now - timedelta(minutes=15)),
        ("m-spam", "Fake Invoice", "finance", "spam", 1, now - timedelta(minutes=25)),
        ("m-pending", "Unclassified Note", "general", None, None, now - timedelta(minutes=2)),
    ]
    await repo.upsert_emails(
        owner_id=DEFAULT_TEST_OWNER_ID,
        emails=[
            UpsertEmailData(
                gmail_message_id=msg_id,
                thread_id=f"th-{msg_id}",
                from_name="Sender",
                from_email=f"{msg_id}@example.com",
                from_domain="example.com",
                subject=subject,
                snippet=f"Snippet for {subject}",
                body_clean=f"Clean body for {subject}",
                received_at=ts,
                has_unsubscribe=tray == "promotional",
                is_reply_to_me=tray == "needs_reply",
                gmail_is_unread=True,
                synced_at=now,
            )
            for msg_id, subject, _, tray, _, ts in specs
        ],
    )
    by_msg = {
        rec.gmail_message_id: rec.id
        for rec in repo.emails.values()
        if rec.owner_id == DEFAULT_TEST_OWNER_ID
    }
    for msg_id, _, topic, tray, urgency, _ in specs:
        if tray is None or urgency is None:
            continue
        eid = by_msg[msg_id]
        await repo.save_email_classification(
            owner_id=DEFAULT_TEST_OWNER_ID,
            email_id=eid,
            result=TriageResult(
                tray=tray,  # type: ignore[arg-type]
                tray_probs={
                    tray: 0.80,
                    "updates": 0.10 if tray != "updates" else 0.80,
                    "needs_reply": 0.05 if tray != "needs_reply" else 0.80,
                    "promotional": 0.03,
                    "sales": 0.01,
                    "spam": 0.01,
                },
                topic=topic,  # type: ignore[arg-type]
                urgency=urgency,
                is_personal=0.85 if tray == "needs_reply" else 0.1,
                low_confidence=msg_id == "m-nr-u4",
                is_calibrated=True,
                model="typesafe-ai/jev",
                provider="jev",
                input_tokens=200,
            ),
            classified_at=now,
        )
    return by_msg


@pytest.mark.asyncio
async def test_feedback_read_and_mark_all_handled_require_auth_401() -> None:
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
        email_classifier=FakeEmailClassifier(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            eid = uuid4()
            for method, path, body in (
                ("POST", f"/api/v1/email/emails/{eid}/read", {"is_read": True}),
                (
                    "POST",
                    f"/api/v1/email/emails/{eid}/feedback",
                    {"kind": "handled", "value": None},
                ),
                ("POST", "/api/v1/email/trays/needs_reply/mark-all-handled", None),
            ):
                resp = await cli.request(method, path, json=body)
                assert resp.status_code == 401
                assert resp.headers["content-type"].startswith("application/problem+json")
                assert resp.json()["code"] == "AUTH_REQUIRED"


@pytest.mark.asyncio
async def test_read_feedback_tray_topic_urgency_ordering_and_mark_all_undo() -> None:
    email_repo = InMemoryEmailRepository()
    by_msg = await _seed_triage_board(email_repo)

    app = create_app(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=email_repo,
        gmail_oauth_client=FakeGmailOAuthClient(),
        gmail_client=FakeGmailClient(),
        email_classifier=FakeEmailClassifier(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            await _login_owner(cli)
            await _connect_gmail(cli)

            # 1. Validation checks (422) and 404 owner/missing checks.
            missing_read = await cli.post(
                f"/api/v1/email/emails/{uuid4()}/read", json={"is_read": True}
            )
            assert missing_read.status_code == 404

            for bad_payload in (
                {"kind": "corrected_tray", "value": None},
                {"kind": "corrected_tray", "value": "invalid_tray"},
                {"kind": "handled", "value": "needs_reply"},
                {"kind": "unhandled", "value": "updates"},
            ):
                bad_resp = await cli.post(
                    f"/api/v1/email/emails/{by_msg['m-nr-u5']}/feedback",
                    json=bad_payload,
                )
                assert bad_resp.status_code == 422

            bad_tray_batch = await cli.post("/api/v1/email/trays/pending/mark-all-handled")
            assert bad_tray_batch.status_code == 422

            # 2. Mark email read / unread persists in is_read.
            read_resp = await cli.post(
                f"/api/v1/email/emails/{by_msg['m-nr-u5']}/read",
                json={"is_read": True},
            )
            assert read_resp.status_code == 200
            assert read_resp.json()["is_read"] is True

            unread_resp = await cli.post(
                f"/api/v1/email/emails/{by_msg['m-nr-u5']}/read",
                json={"is_read": False},
            )
            assert unread_resp.status_code == 200
            assert unread_resp.json()["is_read"] is False

            # 3. needs_reply orders urgency >= 4 / urgency DESC first, then received_at DESC.
            nr_resp = await cli.get("/api/v1/email/emails?tray=needs_reply")
            assert nr_resp.status_code == 200
            assert [e["gmail_message_id"] for e in nr_resp.json()["emails"]] == [
                "m-nr-u5",
                "m-nr-u4",
                "m-nr-u2",
            ]

            # Other views (e.g. all) order by received_at DESC regardless of urgency.
            all_resp = await cli.get("/api/v1/email/emails?tray=all")
            assert all_resp.status_code == 200
            assert all_resp.json()["emails"][0]["gmail_message_id"] == "m-nr-u2"

            # Pending and Topic filtering + query filtering.
            pending_resp = await cli.get("/api/v1/email/emails?tray=pending")
            assert pending_resp.status_code == 200
            assert [e["gmail_message_id"] for e in pending_resp.json()["emails"]] == ["m-pending"]

            career_resp = await cli.get("/api/v1/email/emails?topic=career")
            assert career_resp.status_code == 200
            assert {e["gmail_message_id"] for e in career_resp.json()["emails"]} == {
                "m-nr-u5",
                "m-nr-u2",
            }

            query_resp = await cli.get("/api/v1/email/emails?query=Checkpoint")
            assert query_resp.status_code == 200
            assert [e["gmail_message_id"] for e in query_resp.json()["emails"]] == ["m-nr-u4"]

            # 4. Append-only corrected_tray updates effective_tray & agreement %.
            corr_resp = await cli.post(
                f"/api/v1/email/emails/{by_msg['m-nr-u2']}/feedback",
                json={"kind": "corrected_tray", "value": "updates"},
            )
            assert corr_resp.status_code == 200
            corr_json = corr_resp.json()
            assert corr_json["tray"] == "updates"
            assert corr_json["effective_tray"] == "updates"
            assert corr_json["predicted_tray"] == "needs_reply"
            assert corr_json["corrected_tray"] == "updates"

            # Verify m-nr-u2 moved from needs_reply to updates and stats agreement updated (6/7).
            nr_after = await cli.get("/api/v1/email/emails?tray=needs_reply")
            assert [e["gmail_message_id"] for e in nr_after.json()["emails"]] == [
                "m-nr-u5",
                "m-nr-u4",
            ]
            upd_after = await cli.get("/api/v1/email/emails?tray=updates")
            assert {e["gmail_message_id"] for e in upd_after.json()["emails"]} == {
                "m-nr-u2",
                "m-upd",
            }

            stats_after_corr = (await cli.get("/api/v1/email/stats")).json()
            assert stats_after_corr["classified"] == 7
            assert stats_after_corr["corrected"] == 1
            assert stats_after_corr["agreement"] == pytest.approx(round(6 / 7, 4))
            assert stats_after_corr["needs_reply"] == 2
            assert stats_after_corr["updates"] == 2

            # 5. Mark single item handled -> hidden from active, visible in handled_only.
            handled_resp = await cli.post(
                f"/api/v1/email/emails/{by_msg['m-promo']}/feedback",
                json={"kind": "handled", "value": None},
            )
            assert handled_resp.status_code == 200
            assert handled_resp.json()["is_handled"] is True

            promo_active = await cli.get("/api/v1/email/emails?tray=promotional")
            assert promo_active.json()["total"] == 0

            done_view = await cli.get("/api/v1/email/emails?handled_only=true")
            assert [e["gmail_message_id"] for e in done_view.json()["emails"]] == ["m-promo"]

            promo_incl = await cli.get("/api/v1/email/emails?tray=promotional&include_handled=true")
            assert [e["gmail_message_id"] for e in promo_incl.json()["emails"]] == ["m-promo"]

            # 6. Mark all handled for updates -> returns email_ids; repeatable; undo restores.
            batch_resp = await cli.post("/api/v1/email/trays/updates/mark-all-handled")
            assert batch_resp.status_code == 200
            batch_json = batch_resp.json()
            assert batch_json["tray"] == "updates"
            assert batch_json["count"] == 2
            assert set(batch_json["email_ids"]) == {
                str(by_msg["m-nr-u2"]),
                str(by_msg["m-upd"]),
            }

            batch_empty = await cli.post("/api/v1/email/trays/updates/mark-all-handled")
            assert batch_empty.status_code == 200
            assert batch_empty.json() == {"tray": "updates", "count": 0, "email_ids": []}

            upd_empty = await cli.get("/api/v1/email/emails?tray=updates")
            assert upd_empty.json()["total"] == 0

            # Undo both via unhandled feedback.
            for eid_str in batch_json["email_ids"]:
                undo_resp = await cli.post(
                    f"/api/v1/email/emails/{eid_str}/feedback",
                    json={"kind": "unhandled", "value": None},
                )
                assert undo_resp.status_code == 200
                assert undo_resp.json()["is_handled"] is False

            upd_restored = await cli.get("/api/v1/email/emails?tray=updates")
            assert upd_restored.json()["total"] == 2
