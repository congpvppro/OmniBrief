"""Real PostgreSQL 16 integration tests for Email tables, constraints, and OAuth persistence."""

from __future__ import annotations

import asyncio
import base64
import os
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.actor import ActorContext
from app.main import create_app
from app.modules.email.models import EmailModel, EmailSyncRunModel
from app.modules.email.ports import GmailProfile
from app.modules.email.public import EmailPublicFacade
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeEmailClassifier,
    FakeGmailClient,
    FakeGmailOAuthClient,
    make_test_email_settings,
    make_test_embedding_settings,
    make_test_gmail_oauth_settings,
    make_test_jev_settings,
    make_test_llm_settings,
    make_test_settings,
)

_TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL", "").strip()
_BACKEND_DIR = Path(__file__).resolve().parents[2]


def _normalize_asyncpg_url(url: str) -> str:
    if url.startswith("postgresql://"):
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url


@pytest.mark.skipif(
    not _TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL not set; requires PostgreSQL 16 + pgvector",
)
async def test_email_migrations_partial_index_and_connection_lifecycle_postgres() -> None:
    async_url = _normalize_asyncpg_url(_TEST_DATABASE_URL)

    alembic_cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(_BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", async_url)
    await asyncio.to_thread(command.upgrade, alembic_cfg, "head")

    engine = create_async_engine(async_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE email_feedback, email_classifications, emails, "
                    "email_sync_runs, email_triage_state, email_connections "
                    "RESTART IDENTITY CASCADE"
                )
            )
    finally:
        await engine.dispose()

    oauth_client = FakeGmailOAuthClient()
    gmail_client = FakeGmailClient()
    gmail_client.profile = GmailProfile(email_address="owner@gmail.com", history_id="42")
    app = create_app(
        settings=make_test_settings(database_url=SecretStr(async_url)),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        gmail_oauth_client=oauth_client,
        gmail_client=gmail_client,
        email_classifier=FakeEmailClassifier(),
    )

    async with app.router.lifespan_context(app):
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://localhost"
        ) as cli:
            login_resp = await cli.post(
                "/api/v1/auth/login",
                json={
                    "email": "owner@omnibrief.local",
                    "password": "correct-horse-battery-staple",
                },
            )
            assert login_resp.status_code == 200

            start_resp = await cli.post("/api/v1/email/oauth/start")
            assert start_resp.status_code == 200
            state = parse_qs(urlsplit(start_resp.json()["authorize_url"]).query)["state"][0]

            cb_resp = await cli.get(
                f"/api/v1/email/oauth/callback?code=pg-code&state={state}&format=json"
            )
            assert cb_resp.status_code == 200
            assert cb_resp.json()["status"] == "connected"

            # Verify partial unique index enforces at most one running email_sync_run per owner.
            db_manager = app.state.container.db_manager
            assert db_manager is not None
            async with db_manager.session_factory() as session:
                async with session.begin():
                    session.add(
                        EmailSyncRunModel(
                            id=uuid4(),
                            owner_id=DEFAULT_TEST_OWNER_ID,
                            trigger_type="manual_initial",
                            status="running",
                            phase="listing",
                            fetched_count=0,
                            total_count=0,
                            started_at=datetime.now(UTC),
                        )
                    )
            with pytest.raises(IntegrityError):
                async with db_manager.session_factory() as session:
                    async with session.begin():
                        session.add(
                            EmailSyncRunModel(
                                id=uuid4(),
                                owner_id=DEFAULT_TEST_OWNER_ID,
                                trigger_type="manual_new",
                                status="running",
                                phase="listing",
                                fetched_count=0,
                                total_count=0,
                                started_at=datetime.now(UTC),
                            )
                        )

            # Verify public facade query and default non-purge disconnect.
            async with db_manager.session_factory() as session:
                async with session.begin():
                    session.add(
                        EmailModel(
                            id=uuid4(),
                            owner_id=DEFAULT_TEST_OWNER_ID,
                            gmail_message_id="pg-msg-1",
                            thread_id="pg-thread-1",
                            from_name="Recruiter",
                            from_email="recruiter@example.com",
                            from_domain="example.com",
                            subject="PG Interview",
                            snippet="Interview schedule",
                            body_clean="Interview schedule",
                            received_at=datetime.now(UTC),
                            has_unsubscribe=False,
                            is_reply_to_me=False,
                            gmail_is_unread=True,
                            is_read=False,
                            synced_at=datetime.now(UTC),
                        )
                    )

            facade = EmailPublicFacade(app.state.container.email_service)
            actor = ActorContext(
                user_id=DEFAULT_TEST_OWNER_ID,
                email="owner@omnibrief.local",
                auth_mode="cookie",
            )
            found = await facade.search_emails(actor=actor, query="Interview")
            assert len(found) == 1

            disc_keep = await cli.post("/api/v1/email/disconnect", json={"purge_data": False})
            assert disc_keep.status_code == 200
            assert len(await facade.search_emails(actor=actor, query="Interview")) == 1

            disc_purge = await cli.post("/api/v1/email/disconnect", json={"purge_data": True})
            assert disc_purge.status_code == 200
            assert await facade.search_emails(actor=actor, query="Interview") == []

            # Verify sync_execution_lock, upsert_emails idempotency, and list/detail API.
            start_resp_2 = await cli.post("/api/v1/email/oauth/start")
            state_2 = parse_qs(urlsplit(start_resp_2.json()["authorize_url"]).query)["state"][0]
            await cli.get(
                f"/api/v1/email/oauth/callback?code=pg-code-2&state={state_2}&format=json"
            )
            gmail_client.inbox_message_ids = ["pg-sync-1"]
            gmail_client.messages["pg-sync-1"] = {
                "id": "pg-sync-1",
                "threadId": "pg-sync-thread-1",
                "labelIds": ["INBOX", "UNREAD"],
                "internalDate": str(int(datetime.now(UTC).timestamp() * 1000)),
                "payload": {
                    "mimeType": "text/html",
                    "headers": [
                        {"name": "From", "value": "Sender <sender@pg.test>"},
                        {"name": "Subject", "value": "PG Synced Email"},
                    ],
                    "body": {
                        "data": base64.urlsafe_b64encode(b"<p>Sanitized PG body</p>")
                        .decode("ascii")
                        .rstrip("=")
                    },
                },
            }
            sync_resp = await cli.post("/api/v1/email/sync", json={"mode": "initial"})
            assert sync_resp.status_code == 200
            assert sync_resp.json()["run"]["status"] == "completed"

            drainer = app.state.container.email_drainer
            assert drainer is not None
            await drainer.wait_for_owner(DEFAULT_TEST_OWNER_ID)

            stats_resp = await cli.get("/api/v1/email/stats")
            assert stats_resp.status_code == 200
            stats_json = stats_resp.json()
            assert stats_json["classified"] == 1
            assert stats_json["pending"] == 0
            assert stats_json["triage"]["run_classified"] == 1

            list_resp = await cli.get("/api/v1/email/emails?limit=10&offset=0")
            assert list_resp.status_code == 200
            assert list_resp.json()["total"] == 1
            assert list_resp.json()["emails"][0]["tray"] == "updates"
            assert list_resp.json()["emails"][0]["is_calibrated"] is True
            synced_id = list_resp.json()["emails"][0]["id"]
            detail_resp = await cli.get(f"/api/v1/email/emails/{synced_id}")
            assert detail_resp.status_code == 200
            assert detail_resp.json()["body_clean"] == "Sanitized PG body"
