"""Real PostgreSQL 16 integration tests for Email tables, constraints, and OAuth persistence."""

from __future__ import annotations

import asyncio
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
from app.modules.email.public import EmailPublicFacade
from tests.conftest import (
    DEFAULT_TEST_OWNER_ID,
    FakeGmailOAuthClient,
    make_test_embedding_settings,
    make_test_gmail_oauth_settings,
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
    app = create_app(
        settings=make_test_settings(database_url=SecretStr(async_url)),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        gmail_oauth_client=oauth_client,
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
