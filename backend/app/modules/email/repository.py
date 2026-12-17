"""PostgreSQL repository implementation for the `email` module."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    String,
    Subquery,
    and_,
    case,
    delete,
    desc,
    func,
    insert,
    literal,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.errors import DatabaseUnavailableError, database_error_detail
from app.core.logging import log_event
from app.modules.email.domain import (
    TRAYS,
    ConnectionStatus,
    EmailActionAuditStatus,
    EmailActionType,
    EmailSyncPhase,
    EmailSyncStatus,
    EmailSyncTriggerType,
    EmailTrayFilter,
    FeedbackKind,
    TopicName,
    TrayName,
    TriageProviderName,
    compute_agreement_ratio,
    estimate_triage_cost_usd,
)
from app.modules.email.errors import EmailNotFoundError
from app.modules.email.models import (
    EmailActionAuditLogModel,
    EmailClassificationModel,
    EmailConnectionModel,
    EmailFeedbackModel,
    EmailModel,
    EmailSyncRunModel,
    EmailTriageStateModel,
)
from app.modules.email.ports import (
    EmailActionAuditRecord,
    EmailConnectionRecord,
    EmailStatsRecord,
    EmailSummaryRecord,
    EmailSyncAcquisition,
    EmailSyncRunRecord,
    EmailTriageResetRecord,
    EmailTriageStateRecord,
    TriageResult,
    UpsertEmailData,
)

logger = logging.getLogger("omnibrief.email.repository")


def _email_sync_advisory_lock_key(owner_id: UUID) -> int:
    digest = hashlib.sha256(f"email_sync:{owner_id}".encode("ascii")).digest()[:8]
    return int.from_bytes(digest, byteorder="big", signed=True)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _latest_feedback_subqueries(owner_id: UUID) -> tuple[Subquery, Subquery]:
    """Build DISTINCT ON subqueries resolving latest Tray correction and Handled status."""
    latest_tray_sq = (
        select(
            EmailFeedbackModel.email_id.label("email_id"),
            EmailFeedbackModel.value.label("corrected_tray"),
        )
        .where(
            EmailFeedbackModel.owner_id == owner_id,
            EmailFeedbackModel.kind == "corrected_tray",
            EmailFeedbackModel.value.in_(TRAYS),
        )
        .distinct(EmailFeedbackModel.email_id)
        .order_by(
            EmailFeedbackModel.email_id,
            desc(EmailFeedbackModel.created_at),
            desc(EmailFeedbackModel.id),
        )
        .subquery("latest_tray")
    )
    latest_handled_sq = (
        select(
            EmailFeedbackModel.email_id.label("email_id"),
            EmailFeedbackModel.kind.label("handled_kind"),
        )
        .where(
            EmailFeedbackModel.owner_id == owner_id,
            EmailFeedbackModel.kind.in_(("handled", "unhandled")),
        )
        .distinct(EmailFeedbackModel.email_id)
        .order_by(
            EmailFeedbackModel.email_id,
            desc(EmailFeedbackModel.created_at),
            desc(EmailFeedbackModel.id),
        )
        .subquery("latest_handled")
    )
    return latest_tray_sq, latest_handled_sq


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


def _to_triage_state_record(row: EmailTriageStateModel) -> EmailTriageStateRecord:
    return EmailTriageStateRecord(
        owner_id=row.owner_id,
        active=row.active,
        rate_limited=row.rate_limited,
        next_retry_at=row.next_retry_at,
        last_tick_at=row.last_tick_at,
        run_started_at=row.run_started_at,
        run_finished_at=row.run_finished_at,
        run_classified=row.run_classified,
        run_failed=row.run_failed,
        run_total=row.run_total,
        run_input_tokens=row.run_input_tokens,
        last_error=row.last_error,
        updated_at=row.updated_at,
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
        tray: EmailTrayFilter | None = None,
        topic: TopicName | None = None,
        include_handled: bool = False,
        handled_only: bool = False,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[EmailSummaryRecord], int]:
        bounded_limit = max(1, min(limit, 100))
        bounded_offset = max(0, offset)
        needle = query.strip() if query else ""

        latest_tray_sq, latest_handled_sq = _latest_feedback_subqueries(owner_id)
        effective_tray_expr = func.coalesce(
            latest_tray_sq.c.corrected_tray, EmailClassificationModel.tray
        )

        async with self._session_factory() as session:
            base_filters = [EmailModel.owner_id == owner_id]
            if handled_only:
                base_filters.append(latest_handled_sq.c.handled_kind == "handled")
            elif not include_handled:
                base_filters.append(
                    or_(
                        latest_handled_sq.c.handled_kind.is_(None),
                        latest_handled_sq.c.handled_kind != "handled",
                    )
                )

            if tray == "pending":
                base_filters.append(effective_tray_expr.is_(None))
            elif tray in TRAYS:
                base_filters.append(effective_tray_expr == tray)

            if topic is not None:
                base_filters.append(EmailClassificationModel.topic == topic)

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

            total_stmt = (
                select(func.count(EmailModel.id))
                .select_from(EmailModel)
                .outerjoin(
                    EmailClassificationModel,
                    EmailClassificationModel.email_id == EmailModel.id,
                )
                .outerjoin(latest_tray_sq, latest_tray_sq.c.email_id == EmailModel.id)
                .outerjoin(latest_handled_sq, latest_handled_sq.c.email_id == EmailModel.id)
                .where(*base_filters)
            )
            total = int((await session.scalar(total_stmt)) or 0)

            order_clauses = (
                (
                    desc(
                        case(
                            (EmailClassificationModel.urgency >= 4, 1),
                            else_=0,
                        )
                    ),
                    desc(func.coalesce(EmailClassificationModel.urgency, 0)),
                    desc(EmailModel.received_at),
                    desc(EmailModel.synced_at),
                )
                if tray == "needs_reply"
                else (desc(EmailModel.received_at), desc(EmailModel.synced_at))
            )

            stmt = (
                select(EmailModel, EmailClassificationModel)
                .outerjoin(
                    EmailClassificationModel,
                    EmailClassificationModel.email_id == EmailModel.id,
                )
                .outerjoin(latest_tray_sq, latest_tray_sq.c.email_id == EmailModel.id)
                .outerjoin(latest_handled_sq, latest_handled_sq.c.email_id == EmailModel.id)
                .where(*base_filters)
                .order_by(*order_clauses)
                .offset(bounded_offset)
                .limit(bounded_limit)
            )
            rows = (await session.execute(stmt)).all()
            items = await self._attach_feedback(session, owner_id=owner_id, rows=rows)
            return items, total

    async def set_email_read(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
        is_read: bool,
    ) -> EmailSummaryRecord | None:
        async with self._session_factory() as session:
            async with session.begin():
                updated_id = await session.scalar(
                    update(EmailModel)
                    .where(EmailModel.owner_id == owner_id, EmailModel.id == email_id)
                    .values(is_read=is_read)
                    .returning(EmailModel.id)
                )
                if updated_id is None:
                    return None
        return await self.get_email_by_id(owner_id=owner_id, email_id=email_id)

    async def add_email_feedback(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
        kind: FeedbackKind,
        value: str | None,
        created_at: datetime,
    ) -> EmailSummaryRecord | None:
        async with self._session_factory() as session:
            async with session.begin():
                owned_id = await session.scalar(
                    select(EmailModel.id).where(
                        EmailModel.id == email_id,
                        EmailModel.owner_id == owner_id,
                    )
                )
                if owned_id is None:
                    return None
                session.add(
                    EmailFeedbackModel(
                        email_id=email_id,
                        owner_id=owner_id,
                        kind=kind,
                        value=value,
                        created_at=created_at,
                    )
                )
        return await self.get_email_by_id(owner_id=owner_id, email_id=email_id)

    async def mark_tray_handled(
        self,
        *,
        owner_id: UUID,
        tray: TrayName,
        created_at: datetime,
    ) -> tuple[UUID, ...]:
        latest_tray_sq, latest_handled_sq = _latest_feedback_subqueries(owner_id)
        effective_tray_expr = func.coalesce(
            latest_tray_sq.c.corrected_tray, EmailClassificationModel.tray
        )
        select_stmt = (
            select(
                EmailModel.id,
                literal(owner_id, PG_UUID(as_uuid=True)).label("owner_id"),
                literal("handled", String(32)).label("kind"),
                literal(created_at, DateTime(timezone=True)).label("created_at"),
            )
            .select_from(EmailModel)
            .outerjoin(
                EmailClassificationModel,
                EmailClassificationModel.email_id == EmailModel.id,
            )
            .outerjoin(latest_tray_sq, latest_tray_sq.c.email_id == EmailModel.id)
            .outerjoin(latest_handled_sq, latest_handled_sq.c.email_id == EmailModel.id)
            .where(
                EmailModel.owner_id == owner_id,
                effective_tray_expr == tray,
                or_(
                    latest_handled_sq.c.handled_kind.is_(None),
                    latest_handled_sq.c.handled_kind != "handled",
                ),
            )
            .order_by(desc(EmailModel.received_at))
            .limit(5000)
        )
        insert_stmt = (
            insert(EmailFeedbackModel)
            .from_select(["email_id", "owner_id", "kind", "created_at"], select_stmt)
            .returning(EmailFeedbackModel.email_id)
        )
        async with self._session_factory() as session:
            async with session.begin():
                inserted_ids = (await session.scalars(insert_stmt)).all()
                return tuple(inserted_ids)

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
                pattern = f"%{_escape_like(needle)}%"
                stmt = stmt.where(
                    or_(
                        EmailModel.subject.ilike(pattern, escape="\\"),
                        EmailModel.from_name.ilike(pattern, escape="\\"),
                        EmailModel.from_email.ilike(pattern, escape="\\"),
                        EmailModel.snippet.ilike(pattern, escape="\\"),
                        EmailModel.body_clean.ilike(pattern, escape="\\"),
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
        limit: int = 500,
    ) -> list[EmailSummaryRecord]:
        bounded_limit = max(1, min(limit, 500))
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
                .order_by(
                    EmailModel.received_at.asc(),
                    EmailModel.synced_at.asc(),
                    EmailModel.id.asc(),
                )
                .limit(bounded_limit)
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
            corrected_tray = latest_tray_by_email.get(email.id)
            effective_tray = corrected_tray if corrected_tray is not None else predicted_tray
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
                    is_personal=classification.is_personal if classification is not None else None,
                    low_confidence=(
                        classification.low_confidence if classification is not None else False
                    ),
                    is_calibrated=(
                        classification.is_calibrated if classification is not None else None
                    ),
                    tray_probs=(
                        {str(k): float(v) for k, v in classification.tray_probs_json.items()}
                        if classification is not None and classification.tray_probs_json is not None
                        else None
                    ),
                    classification_model=(
                        classification.model if classification is not None else None
                    ),
                    classification_provider=(
                        cast(TriageProviderName, classification.provider)
                        if classification is not None
                        else None
                    ),
                    predicted_tray=predicted_tray,
                    corrected_tray=corrected_tray,
                )
            )
        return results

    async def count_pending_triage_emails(self, *, owner_id: UUID) -> int:
        async with self._session_factory() as session:
            count = await session.scalar(
                select(func.count(EmailModel.id))
                .outerjoin(
                    EmailClassificationModel,
                    EmailClassificationModel.email_id == EmailModel.id,
                )
                .where(
                    EmailModel.owner_id == owner_id,
                    EmailClassificationModel.email_id.is_(None),
                )
            )
            return int(count or 0)

    async def list_unclassified_emails(
        self,
        *,
        owner_id: UUID,
        limit: int = 5,
    ) -> list[EmailSummaryRecord]:
        bounded_limit = max(1, min(limit, 200))
        async with self._session_factory() as session:
            stmt = (
                select(EmailModel, EmailClassificationModel)
                .outerjoin(
                    EmailClassificationModel,
                    EmailClassificationModel.email_id == EmailModel.id,
                )
                .where(
                    EmailModel.owner_id == owner_id,
                    EmailClassificationModel.email_id.is_(None),
                )
                .order_by(desc(EmailModel.received_at), desc(EmailModel.synced_at))
                .limit(bounded_limit)
            )
            rows = (await session.execute(stmt)).all()
            return await self._attach_feedback(session, owner_id=owner_id, rows=rows)

    async def save_email_classification(
        self,
        *,
        owner_id: UUID,
        email_id: UUID,
        result: TriageResult,
        classified_at: datetime,
    ) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                owned_id = await session.scalar(
                    select(EmailModel.id).where(
                        EmailModel.id == email_id,
                        EmailModel.owner_id == owner_id,
                    )
                )
                if owned_id is None:
                    raise EmailNotFoundError("Requested email was not found.")
                stmt = (
                    pg_insert(EmailClassificationModel)
                    .values(
                        email_id=email_id,
                        tray=result.tray,
                        tray_probs_json=dict(result.tray_probs),
                        topic=result.topic,
                        urgency=result.urgency,
                        is_personal=result.is_personal,
                        low_confidence=result.low_confidence,
                        is_calibrated=result.is_calibrated,
                        model=result.model,
                        provider=result.provider,
                        input_tokens=result.input_tokens,
                        classified_at=classified_at,
                    )
                    .on_conflict_do_update(
                        index_elements=["email_id"],
                        set_={
                            "tray": result.tray,
                            "tray_probs_json": dict(result.tray_probs),
                            "topic": result.topic,
                            "urgency": result.urgency,
                            "is_personal": result.is_personal,
                            "low_confidence": result.low_confidence,
                            "is_calibrated": result.is_calibrated,
                            "model": result.model,
                            "provider": result.provider,
                            "input_tokens": result.input_tokens,
                            "classified_at": classified_at,
                        },
                    )
                )
                await session.execute(stmt)

    async def get_triage_state(self, *, owner_id: UUID) -> EmailTriageStateRecord | None:
        async with self._session_factory() as session:
            row = await session.scalar(
                select(EmailTriageStateModel).where(EmailTriageStateModel.owner_id == owner_id)
            )
            return _to_triage_state_record(row) if row is not None else None

    async def upsert_triage_state(
        self,
        *,
        state: EmailTriageStateRecord,
    ) -> EmailTriageStateRecord:
        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    pg_insert(EmailTriageStateModel)
                    .values(
                        owner_id=state.owner_id,
                        active=state.active,
                        rate_limited=state.rate_limited,
                        next_retry_at=state.next_retry_at,
                        last_tick_at=state.last_tick_at,
                        run_started_at=state.run_started_at,
                        run_finished_at=state.run_finished_at,
                        run_classified=state.run_classified,
                        run_failed=state.run_failed,
                        run_total=state.run_total,
                        run_input_tokens=state.run_input_tokens,
                        last_error=state.last_error,
                        updated_at=state.updated_at,
                    )
                    .on_conflict_do_update(
                        index_elements=["owner_id"],
                        set_={
                            "active": state.active,
                            "rate_limited": state.rate_limited,
                            "next_retry_at": state.next_retry_at,
                            "last_tick_at": state.last_tick_at,
                            "run_started_at": state.run_started_at,
                            "run_finished_at": state.run_finished_at,
                            "run_classified": state.run_classified,
                            "run_failed": state.run_failed,
                            "run_total": state.run_total,
                            "run_input_tokens": state.run_input_tokens,
                            "last_error": state.last_error,
                            "updated_at": state.updated_at,
                        },
                    )
                    .returning(EmailTriageStateModel)
                )
                row = (await session.execute(stmt)).scalar_one()
                return _to_triage_state_record(row)

    async def reset_triage(self, *, owner_id: UUID) -> EmailTriageResetRecord:
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            async with session.begin():
                owner_email_ids = select(EmailModel.id).where(EmailModel.owner_id == owner_id)
                cls_res = await session.execute(
                    delete(EmailClassificationModel).where(
                        EmailClassificationModel.email_id.in_(owner_email_ids)
                    )
                )
                fb_res = await session.execute(
                    delete(EmailFeedbackModel).where(
                        EmailFeedbackModel.owner_id == owner_id,
                        EmailFeedbackModel.kind == "corrected_tray",
                    )
                )
                state_stmt = (
                    pg_insert(EmailTriageStateModel)
                    .values(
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
                        updated_at=now,
                    )
                    .on_conflict_do_update(
                        index_elements=["owner_id"],
                        set_={
                            "active": False,
                            "rate_limited": False,
                            "next_retry_at": None,
                            "last_tick_at": None,
                            "run_started_at": None,
                            "run_finished_at": None,
                            "run_classified": 0,
                            "run_failed": 0,
                            "run_total": 0,
                            "run_input_tokens": 0,
                            "last_error": None,
                            "updated_at": now,
                        },
                    )
                    .returning(EmailTriageStateModel)
                )
                state_row = (await session.execute(state_stmt)).scalar_one()
                pending_count = int(
                    (
                        await session.scalar(
                            select(func.count(EmailModel.id)).where(EmailModel.owner_id == owner_id)
                        )
                    )
                    or 0
                )
                cleared_cls = int(getattr(cls_res, "rowcount", 0) or 0)
                cleared_fb = int(getattr(fb_res, "rowcount", 0) or 0)
                return EmailTriageResetRecord(
                    cleared_classifications=cleared_cls,
                    cleared_corrections=cleared_fb,
                    pending_emails=pending_count,
                    triage=_to_triage_state_record(state_row),
                )

    async def get_email_stats(self, *, owner_id: UUID) -> EmailStatsRecord:
        latest_tray_sq, latest_handled_sq = _latest_feedback_subqueries(owner_id)
        effective_tray_expr = func.coalesce(
            latest_tray_sq.c.corrected_tray, EmailClassificationModel.tray
        )
        is_handled_expr = latest_handled_sq.c.handled_kind == "handled"
        not_handled_expr = or_(
            latest_handled_sq.c.handled_kind.is_(None),
            latest_handled_sq.c.handled_kind != "handled",
        )
        stats_stmt = (
            select(
                func.count(
                    case((and_(not_handled_expr, effective_tray_expr == "needs_reply"), 1))
                ).label("needs_reply"),
                func.count(
                    case((and_(not_handled_expr, effective_tray_expr == "updates"), 1))
                ).label("updates"),
                func.count(
                    case((and_(not_handled_expr, effective_tray_expr == "promotional"), 1))
                ).label("promotional"),
                func.count(case((and_(not_handled_expr, effective_tray_expr == "sales"), 1))).label(
                    "sales"
                ),
                func.count(case((and_(not_handled_expr, effective_tray_expr == "spam"), 1))).label(
                    "spam"
                ),
                func.count(case((EmailClassificationModel.email_id.is_(None), 1))).label("pending"),
                func.count(case((is_handled_expr, 1))).label("done"),
                func.count(case((EmailClassificationModel.email_id.is_not(None), 1))).label(
                    "classified"
                ),
                func.count(
                    case(
                        (
                            and_(
                                EmailClassificationModel.email_id.is_not(None),
                                latest_tray_sq.c.corrected_tray.is_not(None),
                                latest_tray_sq.c.corrected_tray != EmailClassificationModel.tray,
                            ),
                            1,
                        )
                    )
                ).label("corrected"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                and_(
                                    EmailClassificationModel.email_id.is_not(None),
                                    EmailClassificationModel.provider != "llm",
                                ),
                                func.coalesce(EmailClassificationModel.input_tokens, 0),
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("jev_tokens"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                and_(
                                    EmailClassificationModel.email_id.is_not(None),
                                    EmailClassificationModel.provider == "llm",
                                ),
                                func.coalesce(EmailClassificationModel.input_tokens, 0),
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("llm_tokens"),
            )
            .select_from(EmailModel)
            .outerjoin(
                EmailClassificationModel,
                EmailClassificationModel.email_id == EmailModel.id,
            )
            .outerjoin(latest_tray_sq, latest_tray_sq.c.email_id == EmailModel.id)
            .outerjoin(latest_handled_sq, latest_handled_sq.c.email_id == EmailModel.id)
            .where(EmailModel.owner_id == owner_id)
        )

        async with self._session_factory() as session:
            stats_row = cast(
                tuple[int | None, ...],
                tuple((await session.execute(stats_stmt)).one()),
            )
            latest_sync_row = await session.scalar(
                select(EmailSyncRunModel)
                .where(EmailSyncRunModel.owner_id == owner_id)
                .order_by(desc(EmailSyncRunModel.started_at))
                .limit(1)
            )
            triage_row = await session.scalar(
                select(EmailTriageStateModel).where(EmailTriageStateModel.owner_id == owner_id)
            )

        (
            needs_reply_cnt,
            updates_cnt,
            promotional_cnt,
            sales_cnt,
            spam_cnt,
            pending_cnt,
            done_cnt,
            classified_cnt,
            corrected_cnt,
            jev_tokens_sum,
            llm_tokens_sum,
        ) = stats_row

        classified = int(classified_cnt or 0)
        corrected = int(corrected_cnt or 0)
        jev_tokens = int(jev_tokens_sum or 0)
        llm_tokens = int(llm_tokens_sum or 0)

        now = datetime.now(UTC)
        triage_state = (
            _to_triage_state_record(triage_row)
            if triage_row is not None
            else EmailTriageStateRecord(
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
                updated_at=now,
            )
        )
        return EmailStatsRecord(
            needs_reply=int(needs_reply_cnt or 0),
            updates=int(updates_cnt or 0),
            promotional=int(promotional_cnt or 0),
            sales=int(sales_cnt or 0),
            spam=int(spam_cnt or 0),
            pending=int(pending_cnt or 0),
            done=int(done_cnt or 0),
            classified=classified,
            corrected=corrected,
            agreement=compute_agreement_ratio(classified=classified, corrected=corrected),
            estimated_usd=estimate_triage_cost_usd(
                jev_input_tokens=jev_tokens,
                llm_input_tokens=llm_tokens,
            ),
            total_input_tokens=jev_tokens + llm_tokens,
            latest_sync_run=(
                _to_sync_run_record(latest_sync_row) if latest_sync_row is not None else None
            ),
            triage=triage_state,
        )

    async def get_email_by_gmail_message_id(
        self,
        *,
        owner_id: UUID,
        gmail_message_id: str,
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
                    EmailModel.gmail_message_id == gmail_message_id,
                )
                .limit(1)
            )
            rows = (await session.execute(stmt)).all()
            if not rows:
                return None
            items = await self._attach_feedback(session, owner_id=owner_id, rows=rows)
            return items[0] if items else None

    async def record_action_audit(
        self,
        *,
        owner_id: UUID,
        action_type: EmailActionType,
        status: EmailActionAuditStatus,
        target_email_id: UUID | None = None,
        gmail_message_id: str | None = None,
        gmail_draft_id: str | None = None,
        thread_id: str | None = None,
        approval_id: UUID | None = None,
        safe_summary: Mapping[str, object] | None = None,
        trace_id: str | None = None,
        created_at: datetime | None = None,
    ) -> EmailActionAuditRecord:
        now = created_at or datetime.now(UTC)
        model = EmailActionAuditLogModel(
            id=uuid4(),
            owner_id=owner_id,
            action_type=action_type,
            target_email_id=target_email_id,
            gmail_message_id=gmail_message_id,
            gmail_draft_id=gmail_draft_id,
            thread_id=thread_id,
            approval_id=approval_id,
            status=status,
            safe_summary_json=dict(safe_summary or {}),
            trace_id=trace_id,
            created_at=now,
        )
        async with self._session_factory() as session:
            session.add(model)
            await session.commit()
            await session.refresh(model)
            return EmailActionAuditRecord(
                id=model.id,
                owner_id=model.owner_id,
                action_type=cast(EmailActionType, model.action_type),
                target_email_id=model.target_email_id,
                gmail_message_id=model.gmail_message_id,
                gmail_draft_id=model.gmail_draft_id,
                thread_id=model.thread_id,
                approval_id=model.approval_id,
                status=cast(EmailActionAuditStatus, model.status),
                safe_summary=dict(model.safe_summary_json or {}),
                trace_id=model.trace_id,
                created_at=model.created_at,
            )

    async def list_action_audits(
        self,
        *,
        owner_id: UUID,
        limit: int = 50,
    ) -> list[EmailActionAuditRecord]:
        stmt = (
            select(EmailActionAuditLogModel)
            .where(EmailActionAuditLogModel.owner_id == owner_id)
            .order_by(desc(EmailActionAuditLogModel.created_at))
            .limit(max(1, min(limit, 100)))
        )
        async with self._session_factory() as session:
            rows = (await session.scalars(stmt)).all()
            return [
                EmailActionAuditRecord(
                    id=row.id,
                    owner_id=row.owner_id,
                    action_type=cast(EmailActionType, row.action_type),
                    target_email_id=row.target_email_id,
                    gmail_message_id=row.gmail_message_id,
                    gmail_draft_id=row.gmail_draft_id,
                    thread_id=row.thread_id,
                    approval_id=row.approval_id,
                    status=cast(EmailActionAuditStatus, row.status),
                    safe_summary=dict(row.safe_summary_json or {}),
                    trace_id=row.trace_id,
                    created_at=row.created_at,
                )
                for row in rows
            ]
