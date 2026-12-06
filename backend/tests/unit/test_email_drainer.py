"""Unit tests for the durable EmailTriageDrainer burst pacing and 429 pause/resume."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.modules.email.drainer import EmailTriageDrainer
from app.modules.email.errors import (
    ClassifierAuthError,
    ClassifierOutputError,
    ClassifierRateLimitError,
)
from app.modules.email.ports import EmailTriageInput, TriageResult, UpsertEmailData
from tests.conftest import DEFAULT_TEST_OWNER_ID, InMemoryEmailRepository


class _ScriptedClassifier:
    """Deterministic fake classifier supporting 429 rate-limit and auth error scripts."""

    def __init__(self, *, is_configured: bool = True) -> None:
        self._is_configured = is_configured
        self.calls: list[str] = []
        self.scripted_errors: list[Exception | None] = []

    @property
    def is_configured(self) -> bool:
        return self._is_configured

    async def classify(self, email: EmailTriageInput) -> TriageResult:
        self.calls.append(email.subject)
        if self.scripted_errors:
            err = self.scripted_errors.pop(0)
            if err is not None:
                raise err
        is_interview = "interview" in email.subject.lower()
        return TriageResult(
            tray="needs_reply" if is_interview else "updates",
            tray_probs={
                "needs_reply": 0.85 if is_interview else 0.10,
                "updates": 0.10 if is_interview else 0.85,
                "promotional": 0.02,
                "sales": 0.02,
                "spam": 0.01,
            },
            topic="career" if is_interview else "finance",
            urgency=4 if is_interview else 2,
            is_personal=0.9 if is_interview else 0.1,
            low_confidence=False,
            is_calibrated=True,
            model="typesafe-ai/jev",
            provider="jev",
            input_tokens=300,
        )


async def _seed_emails(repo: InMemoryEmailRepository, count: int) -> list[str]:
    base = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    rows: list[UpsertEmailData] = []
    subjects: list[str] = []
    for idx in range(count):
        subj = f"Interview #{idx}" if idx % 2 == 0 else f"Bank Receipt #{idx}"
        subjects.append(subj)
        rows.append(
            UpsertEmailData(
                gmail_message_id=f"gm-{idx}",
                thread_id=f"th-{idx}",
                from_name="Sender",
                from_email=f"sender{idx}@example.com",
                from_domain="example.com",
                subject=subj,
                snippet="Body text",
                body_clean="Body text",
                received_at=base + timedelta(minutes=idx),
                has_unsubscribe=False,
                is_reply_to_me=False,
                gmail_is_unread=True,
                synced_at=base,
            )
        )
    await repo.upsert_emails(owner_id=DEFAULT_TEST_OWNER_ID, emails=rows)
    return subjects


@pytest.mark.asyncio
async def test_drainer_processes_in_bounded_bursts_and_updates_stats() -> None:
    repo = InMemoryEmailRepository()
    await _seed_emails(repo, 3)
    classifier = _ScriptedClassifier()

    current_time = datetime(2026, 12, 6, 14, 0, tzinfo=UTC)
    sleeps: list[float] = []

    def now_fn() -> datetime:
        return current_time

    async def fake_sleep(seconds: float) -> None:
        nonlocal current_time
        sleeps.append(seconds)
        current_time = current_time + timedelta(seconds=seconds)
        await asyncio.sleep(0)

    drainer = EmailTriageDrainer(
        repository=repo,
        classifier=classifier,
        burst_size=2,
        concurrency=1,
        interval_seconds=310.0,
        now_fn=now_fn,
        sleep_fn=fake_sleep,
    )

    state = await drainer.start(owner_id=DEFAULT_TEST_OWNER_ID)
    assert state.active is True
    assert state.run_total == 3

    await drainer.wait_for_owner(DEFAULT_TEST_OWNER_ID)
    assert len(classifier.calls) == 3
    assert sleeps == [310.0]

    stats = await repo.get_email_stats(owner_id=DEFAULT_TEST_OWNER_ID)
    assert stats.pending == 0
    assert stats.classified == 3
    assert stats.needs_reply == 2
    assert stats.updates == 1
    assert stats.total_input_tokens == 900
    assert stats.estimated_usd == pytest.approx(round((900 / 1_000_000) * 0.042, 6))
    assert stats.triage.active is False
    assert stats.triage.rate_limited is False
    assert stats.triage.run_classified == 3
    assert stats.triage.run_total == 3
    assert stats.triage.run_finished_at is not None


@pytest.mark.asyncio
async def test_drainer_pauses_on_429_with_next_retry_at_and_resumes_cleanly() -> None:
    repo = InMemoryEmailRepository()
    await _seed_emails(repo, 2)
    classifier = _ScriptedClassifier()
    classifier.scripted_errors = [
        ClassifierRateLimitError("rate limited", retry_after_seconds=90.0)
    ]

    current_time = datetime(2026, 12, 6, 14, 0, tzinfo=UTC)
    observed_rate_limited: list[tuple[bool, datetime | None]] = []
    cooldown_gate = asyncio.Event()
    cooldown_entered = asyncio.Event()

    def now_fn() -> datetime:
        return current_time

    async def gated_sleep(seconds: float) -> None:
        nonlocal current_time
        state = await repo.get_triage_state(owner_id=DEFAULT_TEST_OWNER_ID)
        assert state is not None
        observed_rate_limited.append((state.rate_limited, state.next_retry_at))
        cooldown_entered.set()
        await cooldown_gate.wait()
        current_time = current_time + timedelta(seconds=seconds)

    drainer = EmailTriageDrainer(
        repository=repo,
        classifier=classifier,
        burst_size=5,
        concurrency=1,
        interval_seconds=310.0,
        now_fn=now_fn,
        sleep_fn=gated_sleep,
    )

    await drainer.start(owner_id=DEFAULT_TEST_OWNER_ID)
    await cooldown_entered.wait()

    # Stopped immediately after 1st email hit 429; did NOT waste call on 2nd email.
    assert len(classifier.calls) == 1
    assert observed_rate_limited == [
        (True, datetime(2026, 12, 6, 14, 1, 30, tzinfo=UTC)),
    ]

    # Release cooldown gate -> drainer resumes and classifies both emails.
    cooldown_gate.set()
    await drainer.wait_for_owner(DEFAULT_TEST_OWNER_ID)

    assert len(classifier.calls) == 3  # 1 failed + 2 succeeded
    final_state = await repo.get_triage_state(owner_id=DEFAULT_TEST_OWNER_ID)
    assert final_state is not None
    assert final_state.active is False
    assert final_state.rate_limited is False
    assert final_state.next_retry_at is None
    assert final_state.run_classified == 2


@pytest.mark.asyncio
async def test_drainer_halts_on_auth_error_and_supports_shutdown() -> None:
    repo = InMemoryEmailRepository()
    await _seed_emails(repo, 2)
    classifier = _ScriptedClassifier()
    classifier.scripted_errors = [ClassifierAuthError("Invalid JEV_API_KEY")]

    drainer = EmailTriageDrainer(
        repository=repo,
        classifier=classifier,
        burst_size=5,
        concurrency=1,
        interval_seconds=310.0,
    )
    await drainer.start(owner_id=DEFAULT_TEST_OWNER_ID)
    await drainer.wait_for_owner(DEFAULT_TEST_OWNER_ID)

    state = await repo.get_triage_state(owner_id=DEFAULT_TEST_OWNER_ID)
    assert state is not None
    assert state.active is False
    assert state.last_error is not None
    assert "Invalid JEV_API_KEY" in state.last_error
    assert len(classifier.calls) == 1

    # Verify shutdown cancels sleeping background tasks cleanly.
    other_owner = uuid4()
    await repo.upsert_emails(
        owner_id=other_owner,
        emails=[
            UpsertEmailData(
                gmail_message_id="other-1",
                thread_id="other-th-1",
                from_name="A",
                from_email="a@example.com",
                from_domain="example.com",
                subject="Hello",
                snippet="Hi",
                body_clean="Hi",
                received_at=datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
                has_unsubscribe=False,
                is_reply_to_me=False,
                gmail_is_unread=True,
                synced_at=datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
            )
        ],
    )
    sleeping = asyncio.Event()

    async def slow_sleep(_seconds: float) -> None:
        sleeping.set()
        await asyncio.sleep(60.0)

    slow_classifier = _ScriptedClassifier()
    slow_drainer = EmailTriageDrainer(
        repository=repo,
        classifier=slow_classifier,
        burst_size=1,
        concurrency=1,
        interval_seconds=310.0,
        sleep_fn=slow_sleep,
    )
    # Seed 2nd email so drainer enters inter-burst sleep after 1st email.
    await repo.upsert_emails(
        owner_id=other_owner,
        emails=[
            UpsertEmailData(
                gmail_message_id="other-2",
                thread_id="other-th-2",
                from_name="B",
                from_email="b@example.com",
                from_domain="example.com",
                subject="Hello 2",
                snippet="Hi 2",
                body_clean="Hi 2",
                received_at=datetime(2026, 12, 6, 12, 1, tzinfo=UTC),
                has_unsubscribe=False,
                is_reply_to_me=False,
                gmail_is_unread=True,
                synced_at=datetime(2026, 12, 6, 12, 1, tzinfo=UTC),
            )
        ],
    )
    await slow_drainer.start(owner_id=other_owner)
    await sleeping.wait()
    await slow_drainer.shutdown()
    assert not slow_drainer.has_active_tasks


@pytest.mark.asyncio
async def test_drainer_concurrent_burst_handles_success_and_item_errors() -> None:
    repo = InMemoryEmailRepository()
    await _seed_emails(repo, 3)
    classifier = _ScriptedClassifier()
    classifier.scripted_errors = [None, ClassifierOutputError("malformed output"), None]

    drainer = EmailTriageDrainer(
        repository=repo,
        classifier=classifier,
        burst_size=3,
        concurrency=2,
        interval_seconds=0.0,
    )
    await drainer.start(owner_id=DEFAULT_TEST_OWNER_ID)
    await drainer.wait_for_owner(DEFAULT_TEST_OWNER_ID)

    state = await repo.get_triage_state(owner_id=DEFAULT_TEST_OWNER_ID)
    assert state is not None
    assert state.active is False
    assert state.run_classified == 2
    assert state.run_failed == 1
    assert state.run_input_tokens == 600
    assert state.last_error == "malformed output"
