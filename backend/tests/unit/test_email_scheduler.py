"""Unit tests for Settings email scheduler defaults and EmailSyncScheduler."""

from __future__ import annotations

import asyncio
import base64
import logging
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.core.config import Settings
from app.core.crypto import SecretBox
from app.main import create_app
from app.modules.email.domain import GMAIL_READONLY_SCOPE
from app.modules.email.drainer import EmailTriageDrainer
from app.modules.email.errors import GmailReauthRequiredError
from app.modules.email.ports import EmailSyncExecutionResult, EmailSyncRunRecord, OAuthTokenBundle
from app.modules.email.service import EmailConnectionView, EmailService, _serialize_token_bundle
from app.workers.email_scheduler import EmailSyncScheduler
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


def test_settings_expose_15m_email_scheduler_defaults() -> None:
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("postgresql+asyncpg://u:p@localhost:5432/db"),
        owner_password=SecretStr("correct-horse-battery-staple"),
        secret_key=SecretStr("test-secret-key-at-least-32-bytes-long!!"),
    )
    assert settings.email_sync_interval_minutes == 15
    assert settings.email_scheduler_enabled is True

    test_defaults = make_test_settings()
    assert test_defaults.email_sync_interval_minutes == 15
    assert test_defaults.email_scheduler_enabled is False


class _StubEmailService:
    def __init__(
        self,
        *,
        status: str = "connected",
        error: Exception | None = None,
        delay_seconds: float = 0.0,
        already_running: bool = False,
    ) -> None:
        self.status = status
        self.status_calls: list[str] = []
        self.sync_calls: list[tuple[str, str, str]] = []
        self._error = error
        self._delay_seconds = delay_seconds
        self._already_running = already_running

    async def get_connection_status(self, *, actor: object) -> EmailConnectionView:
        self.status_calls.append(str(getattr(actor, "user_id", "")))
        return EmailConnectionView(
            status=self.status,  # type: ignore[arg-type]
            gmail_address="owner.inbox@gmail.com" if self.status != "disconnected" else None,
            scopes=["https://www.googleapis.com/auth/gmail.readonly"],
            last_synced_at=None,
            last_error=None,
            oauth_configured=True,
        )

    async def sync_emails(
        self,
        *,
        actor: object,
        mode: str = "initial",
        trigger_type: str | None = None,
        background: bool = False,
    ) -> EmailSyncExecutionResult:
        _ = background
        self.sync_calls.append((str(getattr(actor, "user_id", "")), mode, trigger_type or ""))
        if self._delay_seconds > 0:
            await asyncio.sleep(self._delay_seconds)
        if self._error is not None:
            raise self._error
        now = datetime.now(UTC)
        return EmailSyncExecutionResult(
            run=EmailSyncRunRecord(
                id=uuid4(),
                owner_id=DEFAULT_TEST_OWNER_ID,
                trigger_type="scheduled",
                status="running" if self._already_running else "completed",
                phase="listing" if self._already_running else "done",
                fetched_count=0 if self._already_running else 2,
                total_count=0 if self._already_running else 2,
                started_at=now,
                finished_at=None if self._already_running else now,
                error_summary=None,
            ),
            already_running=self._already_running,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["disconnected", "needs_reauth"])
async def test_email_scheduler_skips_non_connected_states_without_warning_or_error_spam(
    status: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    service = _StubEmailService(status=status)
    scheduler = EmailSyncScheduler(
        email_service=service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=15 * 60,
        run_timeout_seconds=5.0,
    )

    with caplog.at_level(logging.INFO, logger="omnibrief.workers.email_scheduler"):
        result = await scheduler.run_once()

    assert result is None
    assert service.status_calls == [str(DEFAULT_TEST_OWNER_ID)]
    assert service.sync_calls == []
    high_severity = [rec for rec in caplog.records if rec.levelno >= logging.WARNING]
    assert high_severity == []


@pytest.mark.asyncio
async def test_email_scheduler_run_once_executes_scheduled_new_sync_and_survives_errors() -> None:
    service = _StubEmailService(status="connected")
    scheduler = EmailSyncScheduler(
        email_service=service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=15 * 60,
        run_timeout_seconds=5.0,
    )

    result = await scheduler.run_once()
    assert result is not None
    assert result.run.trigger_type == "scheduled"
    assert result.already_running is False
    assert service.sync_calls == [(str(DEFAULT_TEST_OWNER_ID), "new", "scheduled")]

    locked_service = _StubEmailService(status="connected", already_running=True)
    locked_scheduler = EmailSyncScheduler(
        email_service=locked_service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=15 * 60,
        run_timeout_seconds=5.0,
    )
    locked_result = await locked_scheduler.run_once()
    assert locked_result is not None
    assert locked_result.already_running is True

    reauth_service = _StubEmailService(
        status="connected",
        error=GmailReauthRequiredError("Token revoked."),
    )
    reauth_scheduler = EmailSyncScheduler(
        email_service=reauth_service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=15 * 60,
        run_timeout_seconds=5.0,
    )
    assert await reauth_scheduler.run_once() is None

    failing_service = _StubEmailService(
        status="connected",
        error=RuntimeError("transient gmail error"),
    )
    failing_scheduler = EmailSyncScheduler(
        email_service=failing_service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=15 * 60,
        run_timeout_seconds=5.0,
    )
    assert await failing_scheduler.run_once() is None
    assert len(failing_service.sync_calls) == 1


@pytest.mark.asyncio
async def test_email_scheduler_enforces_bounded_run_timeout() -> None:
    slow_service = _StubEmailService(status="connected", delay_seconds=5.0)
    scheduler = EmailSyncScheduler(
        email_service=slow_service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=60.0,
        run_timeout_seconds=0.05,
    )

    result = await scheduler.run_once()
    assert result is None
    assert len(slow_service.sync_calls) == 1


@pytest.mark.asyncio
async def test_email_scheduler_ticks_periodically_and_stops_cleanly() -> None:
    service = _StubEmailService(status="connected")
    scheduler = EmailSyncScheduler(
        email_service=service,  # type: ignore[arg-type]
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=0.02,
        initial_delay_seconds=0.01,
        run_timeout_seconds=1.0,
        shutdown_timeout_seconds=0.5,
    )

    scheduler.start()
    scheduler.start()  # idempotent
    assert scheduler.is_running is True
    await asyncio.sleep(0.08)
    await scheduler.stop()
    await scheduler.stop()  # idempotent
    assert scheduler.is_running is False

    count_after_stop = len(service.sync_calls)
    assert count_after_stop >= 2
    await asyncio.sleep(0.05)
    assert len(service.sync_calls) == count_after_stop


@pytest.mark.asyncio
async def test_fastapi_lifespan_starts_and_stops_email_scheduler_when_enabled() -> None:
    class _SpyScheduler:
        def __init__(self) -> None:
            self.started = False
            self.stopped = False

        def start(self) -> None:
            self.started = True

        async def stop(self) -> None:
            self.stopped = True

    spy = _SpyScheduler()
    app = create_app(
        settings=make_test_settings(email_scheduler_enabled=True),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        news_fetchers={},
        email_repository=InMemoryEmailRepository(),
        gmail_oauth_client=FakeGmailOAuthClient(),
        gmail_client=FakeGmailClient(),
        email_classifier=FakeEmailClassifier(),
        email_scheduler=spy,  # type: ignore[arg-type]
    )

    async with app.router.lifespan_context(app):
        assert spy.started is True
        assert spy.stopped is False
    assert spy.stopped is True


@pytest.mark.asyncio
async def test_email_scheduler_runs_new_sync_with_real_service_and_kicks_drainer() -> None:
    repo = InMemoryEmailRepository()
    oauth_client = FakeGmailOAuthClient()
    gmail_client = FakeGmailClient()
    classifier = FakeEmailClassifier()
    secret_box = SecretBox("test-secret-key-at-least-32-bytes-long!!")
    drainer = EmailTriageDrainer(
        repository=repo,
        classifier=classifier,
        burst_size=5,
        concurrency=1,
        interval_seconds=0.01,
    )
    service = EmailService(
        repository=repo,
        oauth_client=oauth_client,
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        secret_box=secret_box,
        gmail_client=gmail_client,
        settings=make_test_settings(),
        drainer=drainer,
    )
    scheduler = EmailSyncScheduler(
        email_service=service,
        owner_id=DEFAULT_TEST_OWNER_ID,
        owner_email="owner@omnibrief.local",
        interval_seconds=15 * 60,
        run_timeout_seconds=5.0,
    )

    # Disconnected -> skips cleanly.
    assert await scheduler.run_once() is None
    assert repo.sync_runs == []

    # Connected -> runs incremental `new` sync and kicks drainer on new emails.
    bundle = OAuthTokenBundle(
        access_token="ya29.valid",
        refresh_token="1//refresh",
        expires_at_iso=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        scope=GMAIL_READONLY_SCOPE,
    )
    await repo.upsert_connection(
        owner_id=DEFAULT_TEST_OWNER_ID,
        gmail_address="owner.inbox@gmail.com",
        status="connected",
        encrypted_tokens=secret_box.encrypt_json(_serialize_token_bundle(bundle)),
        scopes=GMAIL_READONLY_SCOPE,
        last_error=None,
    )
    await repo.update_connection_sync_checkpoint(
        owner_id=DEFAULT_TEST_OWNER_ID,
        last_history_id="100",
        last_synced_at=datetime.now(UTC) - timedelta(minutes=15),
    )
    now = datetime.now(UTC)
    gmail_client.new_history_message_ids = ["sched-1"]
    gmail_client.messages["sched-1"] = {
        "id": "sched-1",
        "threadId": "sched-t1",
        "labelIds": ["INBOX", "UNREAD"],
        "internalDate": str(int(now.timestamp() * 1000)),
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "From", "value": "Recruiter <hr@acme.ai>"},
                {"name": "Subject", "value": "Interview Invitation"},
            ],
            "body": {
                "data": base64.urlsafe_b64encode(b"Are you free tomorrow?")
                .decode("ascii")
                .rstrip("=")
            },
        },
    }

    res = await scheduler.run_once()
    assert res is not None
    assert res.run.trigger_type == "scheduled"
    assert res.run.status == "completed"
    assert res.run.fetched_count == 1
    await drainer.wait_for_owner(DEFAULT_TEST_OWNER_ID)
    assert classifier.calls == ["Interview Invitation"]

    # Respects DB sync lock when another sync run is already active.
    async with repo.sync_execution_lock(
        owner_id=DEFAULT_TEST_OWNER_ID,
        trigger_type="manual_new",
        stale_after_seconds=600.0,
    ):
        locked_res = await scheduler.run_once()
        assert locked_res is not None
        assert locked_res.already_running is True

    await service.shutdown()
