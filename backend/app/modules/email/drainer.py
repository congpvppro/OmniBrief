"""Durable PostgreSQL-backed background Triage drainer with 429 cooldown handling."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.core.logging import log_event
from app.modules.email.errors import (
    ClassifierAuthError,
    ClassifierError,
    ClassifierNotConfiguredError,
    ClassifierRateLimitError,
)
from app.modules.email.ports import (
    EmailClassifier,
    EmailRepository,
    EmailSummaryRecord,
    EmailTriageInput,
    EmailTriageStateRecord,
)

logger = logging.getLogger("omnibrief.email.drainer")

NowFn = Callable[[], datetime]
SleepFn = Callable[[float], Awaitable[None]]


def default_idle_triage_state(
    *, owner_id: UUID, now: datetime | None = None
) -> EmailTriageStateRecord:
    """Build a clean idle `EmailTriageStateRecord` when no run has been persisted yet."""
    instant = now if now is not None else datetime.now(UTC)
    return EmailTriageStateRecord(
        owner_id=owner_id,
        active=False,
        rate_limited=False,
        next_retry_at=None,
        last_tick_at=None,
        run_started_at=None,
        run_finished_at=None,
        run_classified=0,
        run_failed=0,
        run_total=0,
        run_input_tokens=0,
        last_error=None,
        updated_at=instant,
    )


def _to_triage_input(email: EmailSummaryRecord) -> EmailTriageInput:
    return EmailTriageInput(
        email_id=email.id,
        from_name=email.from_name,
        from_email=email.from_email,
        from_domain=email.from_domain,
        subject=email.subject,
        body_clean=email.body_clean,
        snippet=email.snippet,
        received_at=email.received_at,
        has_unsubscribe=email.has_unsubscribe,
        is_reply_to_me=email.is_reply_to_me,
    )


class EmailTriageDrainer:
    """Background drainer evaluating unclassified Emails in rate-limit-safe bursts."""

    def __init__(
        self,
        *,
        repository: EmailRepository,
        classifier: EmailClassifier,
        burst_size: int = 5,
        concurrency: int = 1,
        interval_seconds: float = 310.0,
        now_fn: NowFn | None = None,
        sleep_fn: SleepFn | None = None,
    ) -> None:
        self._repository = repository
        self._classifier = classifier
        self._burst_size = max(1, burst_size)
        self._concurrency = max(1, concurrency)
        self._interval_seconds = max(0.0, interval_seconds)
        self._now_fn: NowFn = now_fn if now_fn is not None else lambda: datetime.now(UTC)
        self._sleep_fn: SleepFn = sleep_fn if sleep_fn is not None else asyncio.sleep
        self._tasks: dict[UUID, asyncio.Task[None]] = {}
        self._wake_events: dict[UUID, asyncio.Event] = {}

    @property
    def is_enabled(self) -> bool:
        """Return True when the underlying `EmailClassifier` has credentials configured."""
        return bool(getattr(self._classifier, "is_configured", True))

    @property
    def has_active_tasks(self) -> bool:
        """Return True if any owner drainer task is currently running."""
        return any(not task.done() for task in self._tasks.values())

    async def wait_for_owner(self, owner_id: UUID) -> None:
        """Await completion of an owner's active drainer task (used in deterministic tests)."""
        task = self._tasks.get(owner_id)
        if task is not None:
            await task

    async def start(
        self,
        *,
        owner_id: UUID,
        wake_if_sleeping: bool = True,
    ) -> EmailTriageStateRecord:
        """Start or wake the background drainer for `owner_id` and return current state."""
        if not self.is_enabled:
            raise ClassifierNotConfiguredError(
                "Email classifier API key is not configured. Set JEV_API_KEY or LLM_API_KEY."
            )

        existing_task = self._tasks.get(owner_id)
        if existing_task is not None and not existing_task.done():
            if wake_if_sleeping:
                wake_ev = self._wake_events.get(owner_id)
                if wake_ev is not None:
                    wake_ev.set()
            existing_state = await self._repository.get_triage_state(owner_id=owner_id)
            if existing_state is not None:
                return existing_state

        now = self._now_fn()
        pending_count = await self._repository.count_pending_triage_emails(owner_id=owner_id)
        if pending_count == 0:
            existing_state = await self._repository.get_triage_state(owner_id=owner_id)
            if existing_state is not None:
                idle_state = replace(
                    existing_state,
                    active=False,
                    rate_limited=False,
                    next_retry_at=None,
                    updated_at=now,
                )
            else:
                idle_state = default_idle_triage_state(owner_id=owner_id, now=now)
            return await self._repository.upsert_triage_state(state=idle_state)

        initial_state = EmailTriageStateRecord(
            owner_id=owner_id,
            active=True,
            rate_limited=False,
            next_retry_at=None,
            last_tick_at=now,
            run_started_at=now,
            run_finished_at=None,
            run_classified=0,
            run_failed=0,
            run_total=pending_count,
            run_input_tokens=0,
            last_error=None,
            updated_at=now,
        )
        saved_state = await self._repository.upsert_triage_state(state=initial_state)

        wake_event = asyncio.Event()
        self._wake_events[owner_id] = wake_event

        task = asyncio.create_task(
            self._run_loop(owner_id=owner_id, initial_state=saved_state, wake_event=wake_event),
            name=f"omnibrief-email-triage-{owner_id}",
        )
        self._tasks[owner_id] = task
        task.add_done_callback(lambda _t: self._cleanup_task(owner_id, _t))
        return saved_state

    def _cleanup_task(self, owner_id: UUID, task: asyncio.Task[None]) -> None:
        if self._tasks.get(owner_id) is task:
            self._tasks.pop(owner_id, None)
            self._wake_events.pop(owner_id, None)

    async def stop_owner(self, owner_id: UUID) -> None:
        """Cancel and await any running drainer task for `owner_id` before state resets."""
        task = self._tasks.get(owner_id)
        if task is None:
            self._wake_events.pop(owner_id, None)
            return
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        self._cleanup_task(owner_id, task)

    async def shutdown(self) -> None:
        """Cancel and await all running background drainer tasks cleanly."""
        tasks = [t for t in self._tasks.values() if not t.done()]
        if not tasks:
            self._tasks.clear()
            self._wake_events.clear()
            return
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        self._wake_events.clear()

    async def _sleep_interruptible(self, delay: float, wake_event: asyncio.Event) -> None:
        if delay <= 0:
            wake_event.clear()
            return

        async def _do_sleep() -> None:
            await self._sleep_fn(delay)

        sleep_task: asyncio.Task[None] = asyncio.create_task(_do_sleep())
        wake_task: asyncio.Task[bool] = asyncio.create_task(wake_event.wait())
        try:
            done, pending = await asyncio.wait(
                {sleep_task, wake_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for d in done:
                if d is sleep_task:
                    d.result()
        except asyncio.CancelledError:
            sleep_task.cancel()
            wake_task.cancel()
            await asyncio.gather(sleep_task, wake_task, return_exceptions=True)
            raise
        finally:
            wake_event.clear()

    async def _run_loop(
        self,
        *,
        owner_id: UUID,
        initial_state: EmailTriageStateRecord,
        wake_event: asyncio.Event,
    ) -> None:
        state = initial_state
        skipped_ids: set[UUID] = set()

        try:
            while True:
                now = self._now_fn()
                candidates = await self._repository.list_unclassified_emails(
                    owner_id=owner_id,
                    limit=self._burst_size + len(skipped_ids),
                )
                batch = [item for item in candidates if item.id not in skipped_ids][
                    : self._burst_size
                ]
                if not batch:
                    state = replace(
                        state,
                        active=False,
                        rate_limited=False,
                        next_retry_at=None,
                        last_tick_at=now,
                        run_finished_at=now,
                        updated_at=now,
                    )
                    await self._repository.upsert_triage_state(state=state)
                    return

                pending_total = await self._repository.count_pending_triage_emails(
                    owner_id=owner_id
                )
                effective_total = max(
                    state.run_total,
                    state.run_classified + state.run_failed + pending_total,
                )
                if effective_total != state.run_total:
                    state = replace(state, run_total=effective_total, updated_at=now)
                    state = await self._repository.upsert_triage_state(state=state)

                state, rate_limit_seconds, fatal_stop = await self._process_burst(
                    owner_id=owner_id,
                    state=state,
                    batch=batch,
                    skipped_ids=skipped_ids,
                )
                if fatal_stop:
                    return

                if rate_limit_seconds is not None:
                    await self._sleep_interruptible(rate_limit_seconds, wake_event)
                    resumed_at = self._now_fn()
                    state = replace(
                        state,
                        rate_limited=False,
                        next_retry_at=None,
                        last_error=None,
                        updated_at=resumed_at,
                    )
                    state = await self._repository.upsert_triage_state(state=state)
                    continue

                remaining = await self._repository.count_pending_triage_emails(owner_id=owner_id)
                if remaining <= len(skipped_ids):
                    done_at = self._now_fn()
                    state = replace(
                        state,
                        active=False,
                        rate_limited=False,
                        next_retry_at=None,
                        last_tick_at=done_at,
                        run_finished_at=done_at,
                        updated_at=done_at,
                    )
                    await self._repository.upsert_triage_state(state=state)
                    return

                await self._sleep_interruptible(self._interval_seconds, wake_event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            err_at = self._now_fn()
            log_event(
                logger,
                logging.ERROR,
                "email_triage_drainer_crashed",
                owner_id=str(owner_id),
                error_type=type(exc).__name__,
            )
            state = replace(
                state,
                active=False,
                rate_limited=False,
                next_retry_at=None,
                last_tick_at=err_at,
                run_finished_at=err_at,
                last_error=f"Email triage drainer failed ({type(exc).__name__}).",
                updated_at=err_at,
            )
            await self._repository.upsert_triage_state(state=state)

    async def _process_burst(
        self,
        *,
        owner_id: UUID,
        state: EmailTriageStateRecord,
        batch: list[EmailSummaryRecord],
        skipped_ids: set[UUID],
    ) -> tuple[EmailTriageStateRecord, float | None, bool]:
        if self._concurrency <= 1:
            return await self._process_burst_sequential(
                owner_id=owner_id,
                state=state,
                batch=batch,
                skipped_ids=skipped_ids,
            )
        return await self._process_burst_concurrent(
            owner_id=owner_id,
            state=state,
            batch=batch,
            skipped_ids=skipped_ids,
        )

    async def _process_burst_sequential(
        self,
        *,
        owner_id: UUID,
        state: EmailTriageStateRecord,
        batch: list[EmailSummaryRecord],
        skipped_ids: set[UUID],
    ) -> tuple[EmailTriageStateRecord, float | None, bool]:
        current = state
        for item in batch:
            try:
                result = await self._classifier.classify(_to_triage_input(item))
            except ClassifierRateLimitError as exc:
                now = self._now_fn()
                cooldown = (
                    exc.retry_after_seconds
                    if exc.retry_after_seconds is not None and exc.retry_after_seconds > 0
                    else self._interval_seconds
                )
                next_retry = now + timedelta(seconds=cooldown)
                current = replace(
                    current,
                    active=True,
                    rate_limited=True,
                    next_retry_at=next_retry,
                    last_tick_at=now,
                    last_error=exc.detail[:500],
                    updated_at=now,
                )
                current = await self._repository.upsert_triage_state(state=current)
                log_event(
                    logger,
                    logging.WARNING,
                    "email_triage_rate_limited",
                    owner_id=str(owner_id),
                    cooldown_seconds=cooldown,
                )
                return current, cooldown, False
            except (ClassifierAuthError, ClassifierNotConfiguredError) as exc:
                now = self._now_fn()
                current = replace(
                    current,
                    active=False,
                    rate_limited=False,
                    next_retry_at=None,
                    last_tick_at=now,
                    run_finished_at=now,
                    run_failed=current.run_failed + 1,
                    last_error=exc.detail[:500],
                    updated_at=now,
                )
                current = await self._repository.upsert_triage_state(state=current)
                return current, None, True
            except ClassifierError as exc:
                now = self._now_fn()
                skipped_ids.add(item.id)
                current = replace(
                    current,
                    last_tick_at=now,
                    run_failed=current.run_failed + 1,
                    last_error=exc.detail[:500],
                    updated_at=now,
                )
                current = await self._repository.upsert_triage_state(state=current)
                continue

            now = self._now_fn()
            await self._repository.save_email_classification(
                owner_id=owner_id,
                email_id=item.id,
                result=result,
                classified_at=now,
            )
            current = replace(
                current,
                last_tick_at=now,
                run_classified=current.run_classified + 1,
                run_input_tokens=current.run_input_tokens + (result.input_tokens or 0),
                updated_at=now,
            )
            current = await self._repository.upsert_triage_state(state=current)

        return current, None, False

    async def _process_burst_concurrent(
        self,
        *,
        owner_id: UUID,
        state: EmailTriageStateRecord,
        batch: list[EmailSummaryRecord],
        skipped_ids: set[UUID],
    ) -> tuple[EmailTriageStateRecord, float | None, bool]:
        semaphore = asyncio.Semaphore(self._concurrency)
        stop_requested = False

        async def _run_one(
            item: EmailSummaryRecord,
        ) -> tuple[EmailSummaryRecord, object]:
            nonlocal stop_requested
            async with semaphore:
                if stop_requested:
                    return item, None
                try:
                    res = await self._classifier.classify(_to_triage_input(item))
                    return item, res
                except (
                    ClassifierRateLimitError,
                    ClassifierAuthError,
                    ClassifierNotConfiguredError,
                ) as exc:
                    stop_requested = True
                    return item, exc
                except ClassifierError as exc:
                    return item, exc

        outcomes = await asyncio.gather(*(_run_one(item) for item in batch))
        current = state
        rate_limit_seconds: float | None = None
        fatal_stop = False

        for item, outcome in outcomes:
            if outcome is None:
                continue
            now = self._now_fn()
            if isinstance(outcome, ClassifierRateLimitError):
                cooldown = (
                    outcome.retry_after_seconds
                    if outcome.retry_after_seconds is not None and outcome.retry_after_seconds > 0
                    else self._interval_seconds
                )
                rate_limit_seconds = cooldown
                current = replace(
                    current,
                    active=True,
                    rate_limited=True,
                    next_retry_at=now + timedelta(seconds=cooldown),
                    last_tick_at=now,
                    last_error=outcome.detail[:500],
                    updated_at=now,
                )
                continue
            if isinstance(outcome, (ClassifierAuthError, ClassifierNotConfiguredError)):
                fatal_stop = True
                current = replace(
                    current,
                    active=False,
                    rate_limited=False,
                    next_retry_at=None,
                    last_tick_at=now,
                    run_finished_at=now,
                    run_failed=current.run_failed + 1,
                    last_error=outcome.detail[:500],
                    updated_at=now,
                )
                continue
            if isinstance(outcome, ClassifierError):
                skipped_ids.add(item.id)
                current = replace(
                    current,
                    last_tick_at=now,
                    run_failed=current.run_failed + 1,
                    last_error=outcome.detail[:500],
                    updated_at=now,
                )
                continue

            from app.modules.email.ports import TriageResult

            assert isinstance(outcome, TriageResult)
            await self._repository.save_email_classification(
                owner_id=owner_id,
                email_id=item.id,
                result=outcome,
                classified_at=now,
            )
            current = replace(
                current,
                last_tick_at=now,
                run_classified=current.run_classified + 1,
                run_input_tokens=current.run_input_tokens + (outcome.input_tokens or 0),
                updated_at=now,
            )

        current = await self._repository.upsert_triage_state(state=current)
        return current, rate_limit_seconds, fatal_stop
