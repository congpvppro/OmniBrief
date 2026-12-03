"""Async background scheduler running periodic AI News ingestion and retention."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from uuid import UUID

from app.core.actor import ActorContext
from app.core.logging import log_event
from app.modules.news.ports import SyncExecutionResult
from app.modules.news.service import NewsService

logger = logging.getLogger("omnibrief.workers.news_scheduler")


class NewsSyncScheduler:
    """Periodic async worker invoking `NewsService.sync_sources` on a fixed interval."""

    def __init__(
        self,
        *,
        news_service: NewsService,
        owner_id: UUID,
        owner_email: str,
        interval_seconds: float,
        run_timeout_seconds: float,
        shutdown_timeout_seconds: float = 5.0,
        initial_delay_seconds: float | None = None,
    ) -> None:
        self._news_service = news_service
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
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        """Start the background scheduler loop idempotently."""
        if self.is_running:
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._run_loop(), name="news-sync-scheduler")
        log_event(
            logger,
            logging.INFO,
            "news_scheduler_started",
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
        log_event(logger, logging.INFO, "news_scheduler_stopped")

    async def run_once(self) -> SyncExecutionResult | None:
        """Run one bounded scheduled sync tick while keeping loop resilient to errors."""
        actor = ActorContext(
            user_id=self._owner_id,
            email=self._owner_email,
            auth_mode="cookie",
        )
        try:
            async with asyncio.timeout(self._run_timeout_seconds):
                result = await self._news_service.sync_sources(
                    actor=actor,
                    trigger_type="scheduled",
                )
            log_event(
                logger,
                logging.INFO,
                "news_scheduler_tick_completed",
                run_id=str(result.run.id),
                status=result.run.status,
                already_running=result.already_running,
                curated_count=result.run.curated_count,
            )
            return result
        except asyncio.CancelledError:
            log_event(logger, logging.INFO, "news_scheduler_tick_cancelled")
            raise
        except Exception as exc:
            log_event(
                logger,
                logging.ERROR,
                "news_scheduler_tick_failed",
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
