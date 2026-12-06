"""Async background scheduler running periodic read-only Gmail incremental sync."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from uuid import UUID

from app.core.actor import ActorContext
from app.core.logging import log_event
from app.modules.email.errors import GmailNotConnectedError, GmailReauthRequiredError
from app.modules.email.ports import EmailSyncExecutionResult
from app.modules.email.service import EmailService

logger = logging.getLogger("omnibrief.workers.email_scheduler")


class EmailSyncScheduler:
    """Periodic async worker invoking incremental Gmail `new` sync on a fixed interval."""

    def __init__(
        self,
        *,
        email_service: EmailService,
        owner_id: UUID,
        owner_email: str,
        interval_seconds: float,
        run_timeout_seconds: float = 600.0,
        shutdown_timeout_seconds: float = 5.0,
        initial_delay_seconds: float | None = None,
    ) -> None:
        self._email_service = email_service
        self._owner_id = owner_id
        self._owner_email = owner_email
        self._interval_seconds = max(0.001, interval_seconds)
        self._run_timeout_seconds = max(0.001, run_timeout_seconds)
        self._shutdown_timeout_seconds = max(0.01, shutdown_timeout_seconds)
        self._initial_delay_seconds = (
            self._interval_seconds
            if initial_delay_seconds is None
            else max(0.0, initial_delay_seconds)
        )
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    @property
    def is_running(self) -> bool:
        """Return True while the background scheduler loop task is active."""
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        """Start the background email sync scheduler loop idempotently."""
        if self.is_running:
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="email-sync-scheduler")
        log_event(
            logger,
            logging.INFO,
            "email_scheduler_started",
            interval_seconds=self._interval_seconds,
            initial_delay_seconds=self._initial_delay_seconds,
        )

    async def stop(self) -> None:
        """Request graceful stop and await or cancel the scheduler task cleanly."""
        self._stop_event.set()
        task = self._task
        self._task = None
        if task is None:
            return
        if not task.done():
            try:
                await asyncio.wait_for(
                    asyncio.shield(task),
                    timeout=self._shutdown_timeout_seconds,
                )
            except TimeoutError:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            except asyncio.CancelledError:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        else:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        log_event(logger, logging.INFO, "email_scheduler_stopped")

    async def run_once(self) -> EmailSyncExecutionResult | None:
        """Run one bounded incremental `new` sync tick when Gmail is connected."""
        actor = ActorContext(
            user_id=self._owner_id,
            email=self._owner_email,
            auth_mode="cookie",
        )
        try:
            async with asyncio.timeout(self._run_timeout_seconds):
                connection = await self._email_service.get_connection_status(actor=actor)
                if connection.status != "connected":
                    log_event(
                        logger,
                        logging.INFO,
                        "email_scheduler_tick_skipped",
                        status=connection.status,
                    )
                    return None
                result = await self._email_service.sync_emails(
                    actor=actor,
                    mode="new",
                    trigger_type="scheduled",
                )
            log_event(
                logger,
                logging.INFO,
                "email_scheduler_tick_completed",
                run_id=str(result.run.id),
                status=result.run.status,
                already_running=result.already_running,
                fetched_count=result.run.fetched_count,
            )
            return result
        except asyncio.CancelledError:
            log_event(logger, logging.INFO, "email_scheduler_tick_cancelled")
            raise
        except (GmailNotConnectedError, GmailReauthRequiredError) as exc:
            log_event(
                logger,
                logging.INFO,
                "email_scheduler_tick_skipped",
                reason=exc.code,
            )
            return None
        except Exception as exc:
            log_event(
                logger,
                logging.ERROR,
                "email_scheduler_tick_failed",
                error_type=type(exc).__name__,
            )
            return None

    async def _run_loop(self) -> None:
        delay = self._initial_delay_seconds
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                break
            except TimeoutError:
                pass

            delay = self._interval_seconds
            if self._stop_event.is_set():
                break
            await self.run_once()
