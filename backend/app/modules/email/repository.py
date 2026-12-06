"""PostgreSQL repository implementation for the `email` module."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import delete, desc, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import DatabaseUnavailableError, database_error_detail
from app.core.logging import log_event
from app.modules.email.domain import (
    ConnectionStatus,
    EmailSyncPhase,
    EmailSyncStatus,
    EmailSyncTriggerType,
    TopicName,
    TrayName,
)
from app.modules.email.models import (
    EmailClassificationModel,
    EmailConnectionModel,
    EmailFeedbackModel,
    EmailModel,
    EmailSyncRunModel,
    EmailTriageStateModel,
)
from app.modules.email.ports import (
    EmailConnectionRecord,
    EmailSummaryRecord,
    EmailSyncAcquisition,
    EmailSyncRunRecord,
    UpsertEmailData,
)

logger = logging.getLogger("omnibrief.email.repository")


def _email_sync_advisory_lock_key(owner_id: UUID) -> int:
    digest = hashlib.sha256(f"email_sync:{owner_id}".encode("ascii")).digest()[:8]
    return int.from_bytes(digest, byteorder="big", signed=True)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _to_connection_record(row: EmailConnectionModel) -> EmailConnectionRecord:
    return EmailConnectionRecord(
        id=row.id,
        owner_id=row.owner_id,
        gmail_address=row.gmail_address,
        status=cast(ConnectionStatus, row.status),
        encrypted_tokens=row.encrypted_tokens,
        scopes=row.scopes,
        last_history_id=row.last_history_id,
        last_synced_at=row.last_synced_at,
        last_error=row.last_error,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_sync_run_record(row: EmailSyncRunModel) -> EmailSyncRunRecord:
    return EmailSyncRunRecord(
        id=row.id,
        owner_id=row.owner_id,
        trigger_type=cast(EmailSyncTriggerType, row.trigger_type),
        status=cast(EmailSyncStatus, row.status),
        phase=cast(EmailSyncPhase, row.phase),
        fetched_count=row.fetched_count,
        total_count=row.total_count,
        started_at=row.started_at,
        finished_at=row.finished_at,
        error_summary=row.error_summary,
    )


class SqlEmailRepository:
    """Async SQLAlchemy 2.x repository enforcing `owner_id` scoping on all queries."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_connection(self, *, owner_id: UUID) -> EmailConnectionRecord | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(EmailConnectionModel).where(EmailConnectionModel.owner_id == owner_id)
            )
            return _to_connection_record(row) if row is not None else None

    async def upsert_connection(
        self,
        *,
        owner_id: UUID,
        gmail_address: str | None,
        status: ConnectionStatus,
        encrypted_tokens: str | None,
        scopes: str | None,
        last_error: str | None,
    ) -> EmailConnectionRecord:
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    pg_insert(EmailConnectionModel)
                    .values(
                        id=uuid4(),
                        owner_id=owner_id,
                        gmail_address=gmail_address,
                        status=status,
                        encrypted_tokens=encrypted_tokens,
                        scopes=scopes,
                        last_error=last_error,
                        created_at=now,
                        updated_at=now,
                    )
                    .on_conflict_do_update(
                        index_elements=["owner_id"],
                        set_={
                            "gmail_address": gmail_address,
                            "status": status,
                            "encrypted_tokens": encrypted_tokens,
                            "scopes": scopes,
                            "last_error": last_error,
                            "updated_at": now,
                        },
                    )
                    .returning(EmailConnectionModel)
                )
                row = (await session.execute(stmt)).scalar_one()
                return _to_connection_record(row)

    async def update_connection_status(
        self,
        *,
        owner_id: UUID,
        status: ConnectionStatus,
        last_error: str | None = None,
        encrypted_tokens: str | None = None,
        update_tokens: bool = False,
    ) -> EmailConnectionRecord | None:
        now = datetime.now(UTC)
        values: dict[str, object] = {
            "status": status,
            "last_error": last_error,
            "updated_at": now,
        }
        if update_tokens:
            values["encrypted_tokens"] = encrypted_tokens

        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    update(EmailConnectionModel)
                    .where(EmailConnectionModel.owner_id == owner_id)
                    .values(**values)
                    .returning(EmailConnectionModel)
                )
                row = (await session.execute(stmt)).scalar_one_or_none()
                return _to_connection_record(row) if row is not None else None

    async def update_connection_sync_checkpoint(
        self,
        *,
        owner_id: UUID,
        last_history_id: str | None,
        last_synced_at: datetime,
        gmail_address: str | None = None,
    ) -> EmailConnectionRecord | None:
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            async with session.begin():
                existing = await session.scalar(
                    select(EmailConnectionModel).where(EmailConnectionModel.owner_id == owner_id)
                )
                if existing is None:
                    return None
                values: dict[str, object] = {
                    "last_synced_at": last_synced_at,
                    "last_error": None,
                    "updated_at": now,
                }
                if last_history_id is not None:
                    values["last_history_id"] = last_history_id
                if gmail_address and not existing.gmail_address:
                    values["gmail_address"] = gmail_address
                stmt = (
                    update(EmailConnectionModel)
                    .where(EmailConnectionModel.owner_id == owner_id)
                    .values(**values)
                    .returning(EmailConnectionModel)
                )
                row = (await session.execute(stmt)).scalar_one_or_none()
                return _to_connection_record(row) if row is not None else None

    async def disconnect_connection(
        self,
        *,
        owner_id: UUID,
        purge_data: bool,
    ) -> EmailConnectionRecord | None:
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            async with session.begin():
                if purge_data:
                    await session.execute(delete(EmailModel).where(EmailModel.owner_id == owner_id))
                    await session.execute(
                        delete(EmailSyncRunModel).where(EmailSyncRunModel.owner_id == owner_id)
                    )
                    await session.execute(
                        delete(EmailTriageStateModel).where(
                            EmailTriageStateModel.owner_id == owner_id
                        )
                    )

                update_values: dict[str, object] = {
                    "status": "disconnected",
                    "encrypted_tokens": None,
                    "last_error": None,
                    "updated_at": now,
                }
                if purge_data:
                    update_values["gmail_address"] = None
                    update_values["scopes"] = None
                    update_values["last_history_id"] = None
                    update_values["last_synced_at"] = None

                stmt = (
                    update(EmailConnectionModel)
                    .where(EmailConnectionModel.owner_id == owner_id)
                    .values(**update_values)
                    .returning(EmailConnectionModel)
                )
                row = (await session.execute(stmt)).scalar_one_or_none()
                return _to_connection_record(row) if row is not None else None

    @asynccontextmanager
    async def sync_execution_lock(
        self,
        *,
        owner_id: UUID,
        trigger_type: EmailSyncTriggerType,
        stale_after_seconds: float,
    ) -> AsyncIterator[EmailSyncAcquisition]:
        """Acquire a per-owner PostgreSQL advisory lock + durable `running` row."""
        lock_key = _email_sync_advisory_lock_key(owner_id)
        lock_held = False
        acquisition: EmailSyncAcquisition | None = None
        lock_session: AsyncSession | None = None

        async with AsyncExitStack() as stack:
            try:
                lock_session = await stack.enter_async_context(self._session_factory())
                now = datetime.now(UTC)
                stale_cutoff = now - timedelta(seconds=stale_after_seconds)

                async with lock_session.begin():
                    got_lock = bool(
                        (
                            await lock_session.execute(
                                text("SELECT pg_try_advisory_lock(:key)"),
                                {"key": lock_key},
                            )
                        ).scalar_one()
                    )
                    if got_lock:
                        lock_held = True
                        running_rows = (
                            await lock_session.scalars(
                                select(EmailSyncRunModel)
                                .where(
                                    EmailSyncRunModel.owner_id == owner_id,
                                    EmailSyncRunModel.status == "running",
                                )
                                .order_by(desc(EmailSyncRunModel.started_at))
                            )
                        ).all()
                        fresh_running = next(
                            (row for row in running_rows if row.started_at >= stale_cutoff),
                            None,
                        )
                        stale_ids = [
                            row.id for row in running_rows if row.started_at < stale_cutoff
                        ]
                        if stale_ids:
                            await lock_session.execute(
                                update(EmailSyncRunModel)
                                .where(EmailSyncRunModel.id.in_(stale_ids))
                                .values(
                                    status="failed",
                                    error_summary="Recovered stale running email sync.",
                                    finished_at=now,
                                )
                            )
                        if fresh_running is not None:
                            await lock_session.execute(
                                text("SELECT pg_advisory_unlock(:key)"),
                                {"key": lock_key},
                            )
                            lock_held = False
                            acquisition = EmailSyncAcquisition(
                                run=_to_sync_run_record(fresh_running),
                                acquired=False,
                            )
                        else:
                            new_run = EmailSyncRunModel(
                                id=uuid4(),
                                owner_id=owner_id,
                                trigger_type=trigger_type,
                                status="running",
                                phase="listing",
                                fetched_count=0,
                                total_count=0,
                                started_at=now,
                                finished_at=None,
                                error_summary=None,
                            )
                            lock_session.add(new_run)
                            await lock_session.flush()
                            acquisition = EmailSyncAcquisition(
                                run=_to_sync_run_record(new_run),
                                acquired=True,
                            )
            except DatabaseUnavailableError:
                if lock_session is not None and lock_held:
                    await self._unlock_session_safely(lock_session, lock_key=lock_key)
                raise
            except (ConnectionError, TimeoutError, OSError, SQLAlchemyError) as exc:
                if lock_session is not None and lock_held:
                    await self._unlock_session_safely(lock_session, lock_key=lock_key)
                log_event(
                    logger,
                    logging.ERROR,
                    "email_repository_db_error",
                    error_type=type(exc).__name__,
                )
                raise DatabaseUnavailableError(database_error_detail(exc)) from exc
            except BaseException:
                if lock_session is not None and lock_held:
                    await self._unlock_session_safely(lock_session, lock_key=lock_key)
                raise

            if not lock_held:
                await stack.aclose()
                if acquisition is None:
                    active_run = await self._wait_for_active_running_run(owner_id=owner_id)
                    if active_run is None:
                        active_run = await self.get_latest_sync_run(owner_id=owner_id)
                    if active_run is None:
                        raise DatabaseUnavailableError(
                            "Email sync lock is held, but no active sync run was found."
                        )
                    acquisition = EmailSyncAcquisition(run=active_run, acquired=False)
                yield acquisition
                return

            assert acquisition is not None
            assert lock_session is not None
            try:
                yield acquisition
            finally:
                await self._unlock_session_safely(lock_session, lock_key=lock_key)

    async def _wait_for_active_running_run(self, *, owner_id: UUID) -> EmailSyncRunRecord | None:
        for attempt in range(5):
            async with self._session_factory() as session:
                row = await session.scalar(
                    select(EmailSyncRunModel)
                    .where(
                        EmailSyncRunModel.owner_id == owner_id,
                        EmailSyncRunModel.status == "running",
                    )
                    .order_by(desc(EmailSyncRunModel.started_at))
                    .limit(1)
                )
                if row is not None:
                    return _to_sync_run_record(row)
            if attempt < 4:
                await asyncio.sleep(0.02)
        return None

    async def _unlock_session_safely(self, lock_session: AsyncSession, *, lock_key: int) -> None:
        cleanup_errors = (
            ConnectionError,
            TimeoutError,
            OSError,
            SQLAlchemyError,
            asyncio.CancelledError,
        )
        try:
            await lock_session.execute(
                text("SELECT pg_advisory_unlock(:key)"),
                {"key": lock_key},
            )
            await lock_session.commit()
        except cleanup_errors as exc:
            cancelled_exc = exc if isinstance(exc, asyncio.CancelledError) else None
            try:
                await lock_session.invalidate()
            except asyncio.CancelledError as inv_exc:
                if cancelled_exc is None:
                    cancelled_exc = inv_exc
            except (ConnectionError, TimeoutError, OSError, SQLAlchemyError):
                pass
            if cancelled_exc is exc:
                raise
            if cancelled_exc is not None:
                raise cancelled_exc from exc

    async def update_sync_run_progress(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        phase: EmailSyncPhase,
        fetched_count: int,
        total_count: int,
    ) -> EmailSyncRunRecord:
        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    update(EmailSyncRunModel)
                    .where(
                        EmailSyncRunModel.id == run_id,
                        EmailSyncRunModel.owner_id == owner_id,
                    )
                    .values(
                        phase=phase,
                        fetched_count=fetched_count,
                        total_count=total_count,
                    )
                    .returning(EmailSyncRunModel)
                )
                row = (await session.execute(stmt)).scalar_one()
                return _to_sync_run_record(row)

    async def complete_sync_run(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        fetched_count: int,
        total_count: int,
    ) -> EmailSyncRunRecord:
        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    update(EmailSyncRunModel)
                    .where(
                        EmailSyncRunModel.id == run_id,
                        EmailSyncRunModel.owner_id == owner_id,
                    )
                    .values(
                        status="completed",
                        phase="done",
                        fetched_count=fetched_count,
                        total_count=total_count,
                        finished_at=datetime.now(UTC),
                        error_summary=None,
                    )
                    .returning(EmailSyncRunModel)
                )
                row = (await session.execute(stmt)).scalar_one()
                return _to_sync_run_record(row)

    async def fail_sync_run(
        self,
        *,
        run_id: UUID,
        owner_id: UUID,
        error_summary: str,
        fetched_count: int,
        total_count: int,
    ) -> EmailSyncRunRecord:
        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    update(EmailSyncRunModel)
                    .where(
                        EmailSyncRunModel.id == run_id,
                        EmailSyncRunModel.owner_id == owner_id,
                    )
                    .values(
                        status="failed",
                        phase="done",
                        fetched_count=fetched_count,
                        total_count=total_count,
                        finished_at=datetime.now(UTC),
                        error_summary=error_summary[:500],
                    )
                    .returning(EmailSyncRunModel)
                )
                row = (await session.execute(stmt)).scalar_one()
                return _to_sync_run_record(row)

    async def get_latest_sync_run(self, *, owner_id: UUID) -> EmailSyncRunRecord | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(EmailSyncRunModel)
                .where(EmailSyncRunModel.owner_id == owner_id)
                .order_by(desc(EmailSyncRunModel.started_at))
                .limit(1)
            )
            return _to_sync_run_record(row) if row is not None else None

    async def get_oldest_received_at(self, *, owner_id: UUID) -> datetime | None:
        async with self._session_factory() as session:
            return await session.scalar(
                select(func.min(EmailModel.received_at)).where(EmailModel.owner_id == owner_id)
            )

    async def upsert_emails(
        self,
        *,
        owner_id: UUID,
        emails: Sequence[UpsertEmailData],
    ) -> int:
        if not emails:
            return 0
        async with self._session_factory() as session:
            async with session.begin():
                for item in emails:
                    stmt = (
                        pg_insert(EmailModel)
                        .values(
                            id=uuid4(),
                            owner_id=owner_id,
                            gmail_message_id=item.gmail_message_id,
                            thread_id=item.thread_id,
                            from_name=item.from_name,
                            from_email=item.from_email,
                            from_domain=item.from_domain,
                            subject=item.subject,
                            snippet=item.snippet,
                            body_clean=item.body_clean,
                            received_at=item.received_at,
                            has_unsubscribe=item.has_unsubscribe,
                            is_reply_to_me=item.is_reply_to_me,
                            gmail_is_unread=item.gmail_is_unread,
                            is_read=False,
                            synced_at=item.synced_at,
                        )
                        .on_conflict_do_update(
                            index_elements=["owner_id", "gmail_message_id"],
                            set_={
                                "thread_id": item.thread_id,
                                "from_name": item.from_name,
                                "from_email": item.from_email,
                                "from_domain": item.from_domain,
                                "subject": item.subject,
                                "snippet": item.snippet,
                                "body_clean": item.body_clean,
                                "received_at": item.received_at,
                                "has_unsubscribe": item.has_unsubscribe,
                                "is_reply_to_me": item.is_reply_to_me,
                                "gmail_is_unread": item.gmail_is_unread,
                                "synced_at": item.synced_at,
                            },
                        )
                    )
                    await session.execute(stmt)
        return len(emails)

    async def list_emails(
        self,
        *,
        owner_id: UUID,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[EmailSummaryRecord], int]:
        bounded_limit = max(1, min(limit, 100))
        bounded_offset = max(0, offset)
        needle = query.strip() if query else ""

        async with self._session_factory() as session:
            base_filters = [EmailModel.owner_id == owner_id]
            if needle:
                pattern = f"%{_escape_like(needle)}%"
                base_filters.append(
                    or_(
                        EmailModel.subject.ilike(pattern, escape="\\"),
                        EmailModel.from_name.ilike(pattern, escape="\\"),
                        EmailModel.from_email.ilike(pattern, escape="\\"),
                        EmailModel.snippet.ilike(pattern, escape="\\"),
                        EmailModel.body_clean.ilike(pattern, escape="\\"),
                    )
                )

            total = int(
                (await session.scalar(select(func.count(EmailModel.id)).where(*base_filters))) or 0
            )
            stmt = (
                select(EmailModel, EmailClassificationModel)
                .outerjoin(
                    EmailClassificationModel,
                    EmailClassificationModel.email_id == EmailModel.id,
                )
                .where(*base_filters)
                .order_by(desc(EmailModel.received_at), desc(EmailModel.synced_at))
                .offset(bounded_offset)
                .limit(bounded_limit)
            )
            rows = (await session.execute(stmt)).all()
            items = await self._attach_feedback(session, owner_id=owner_id, rows=rows)
            return items, total

    async def get_email_by_id(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
    ) -> EmailSummaryRecord | None:
        async with self._session_factory() as session:
            stmt = (
                select(EmailModel, EmailClassificationModel)
                .outerjoin(
                    EmailClassificationModel,
                    EmailClassificationModel.email_id == EmailModel.id,
                )
                .where(
                    EmailModel.owner_id == owner_id,
                    EmailModel.id == email_id,
                )
                .limit(1)
            )
            rows = (await session.execute(stmt)).all()
            if not rows:
                return None
            items = await self._attach_feedback(session, owner_id=owner_id, rows=rows)
            return items[0] if items else None

    async def search_emails(
        self,
        *,
        owner_id: UUID,
        query: str,
        limit: int = 20,
    ) -> list[EmailSummaryRecord]:
        bounded_limit = max(1, min(limit, 100))
        needle = query.strip()
        async with self._session_factory() as session:
            stmt = (
                select(EmailModel, EmailClassificationModel)
                .outerjoin(
                    EmailClassificationModel,
                    EmailClassificationModel.email_id == EmailModel.id,
                )
                .where(EmailModel.owner_id == owner_id)
            )
            if needle:
                pattern = f"%{needle}%"
                stmt = stmt.where(
                    or_(
                        EmailModel.subject.ilike(pattern),
                        EmailModel.from_name.ilike(pattern),
                        EmailModel.from_email.ilike(pattern),
                        EmailModel.snippet.ilike(pattern),
                        EmailModel.body_clean.ilike(pattern),
                    )
                )
            stmt = stmt.order_by(desc(EmailModel.received_at)).limit(bounded_limit)
            rows = (await session.execute(stmt)).all()
            return await self._attach_feedback(session, owner_id=owner_id, rows=rows)

    async def get_email_thread(
        self,
        *,
        owner_id: UUID,
        thread_id: str,
    ) -> list[EmailSummaryRecord]:
        async with self._session_factory() as session:
            stmt = (
                select(EmailModel, EmailClassificationModel)
                .outerjoin(
                    EmailClassificationModel,
                    EmailClassificationModel.email_id == EmailModel.id,
                )
                .where(
                    EmailModel.owner_id == owner_id,
                    EmailModel.thread_id == thread_id,
                )
                .order_by(EmailModel.received_at.asc())
            )
            rows = (await session.execute(stmt)).all()
            return await self._attach_feedback(session, owner_id=owner_id, rows=rows)

    async def _attach_feedback(
        self,
        session: AsyncSession,
        *,
        owner_id: UUID,
        rows: list[tuple[EmailModel, EmailClassificationModel | None]] | object,
    ) -> list[EmailSummaryRecord]:
        row_list = list(cast(list[tuple[EmailModel, EmailClassificationModel | None]], rows))
        if not row_list:
            return []
        email_ids = [email.id for email, _ in row_list]
        fb_rows = (
            await session.scalars(
                select(EmailFeedbackModel)
                .where(
                    EmailFeedbackModel.owner_id == owner_id,
                    EmailFeedbackModel.email_id.in_(email_ids),
                )
                .order_by(desc(EmailFeedbackModel.created_at), desc(EmailFeedbackModel.id))
            )
        ).all()

        latest_tray_by_email: dict[UUID, TrayName] = {}
        handled_by_email: dict[UUID, bool] = {}
        for fb in fb_rows:
            if (
                fb.kind == "corrected_tray"
                and fb.email_id not in latest_tray_by_email
                and fb.value in ("needs_reply", "updates", "promotional", "sales", "spam")
            ):
                latest_tray_by_email[fb.email_id] = cast(TrayName, fb.value)
            elif fb.kind in ("handled", "unhandled") and fb.email_id not in handled_by_email:
                handled_by_email[fb.email_id] = fb.kind == "handled"

        results: list[EmailSummaryRecord] = []
        for email, classification in row_list:
            predicted_tray = (
                cast(TrayName, classification.tray) if classification is not None else None
            )
            effective_tray = latest_tray_by_email.get(email.id, predicted_tray)
            results.append(
                EmailSummaryRecord(
                    id=email.id,
                    owner_id=email.owner_id,
                    gmail_message_id=email.gmail_message_id,
                    thread_id=email.thread_id,
                    from_name=email.from_name,
                    from_email=email.from_email,
                    from_domain=email.from_domain,
                    subject=email.subject,
                    snippet=email.snippet,
                    body_clean=email.body_clean,
                    received_at=email.received_at,
                    is_read=email.is_read,
                    tray=effective_tray,
                    topic=(
                        cast(TopicName, classification.topic)
                        if classification is not None
                        else None
                    ),
                    urgency=classification.urgency if classification is not None else None,
                    is_handled=handled_by_email.get(email.id, False),
                    has_unsubscribe=email.has_unsubscribe,
                    is_reply_to_me=email.is_reply_to_me,
                    gmail_is_unread=email.gmail_is_unread,
                    synced_at=email.synced_at,
                )
            )
        return results
