"""PostgreSQL repository implementation for the `email` module."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import delete, desc, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.modules.email.domain import ConnectionStatus, TopicName, TrayName
from app.modules.email.models import (
    EmailClassificationModel,
    EmailConnectionModel,
    EmailFeedbackModel,
    EmailModel,
    EmailSyncRunModel,
    EmailTriageStateModel,
)
from app.modules.email.ports import EmailConnectionRecord, EmailSummaryRecord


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
                )
            )
        return results
