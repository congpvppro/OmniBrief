"""SQLAlchemy async repository owned strictly by the `chat` module (`BE-03`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.modules.chat.domain import ChatMessageRecord, ChatRole, ChatSessionRecord
from app.modules.chat.models import ChatMessageModel, ChatSessionModel


def _to_session_record(row: ChatSessionModel) -> ChatSessionRecord:
    return ChatSessionRecord(
        id=row.id,
        owner_id=row.owner_id,
        title=row.title,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_message_record(row: ChatMessageModel) -> ChatMessageRecord:
    raw_role = row.role
    role: ChatRole = "assistant" if raw_role == "assistant" else "user"
    return ChatMessageRecord(
        id=row.id,
        session_id=row.session_id,
        owner_id=row.owner_id,
        role=role,
        content=row.content,
        evidence=tuple(dict(item) for item in (row.evidence_json or ())),
        metadata=dict(row.metadata_json or {}),
        created_at=row.created_at,
    )


class SqlChatRepository:
    """PostgreSQL-backed `ChatRepository` enforcing strict `owner_id` filtering."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def list_sessions(
        self, *, owner_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[ChatSessionRecord]:
        stmt = (
            select(ChatSessionModel)
            .where(ChatSessionModel.owner_id == owner_id)
            .order_by(ChatSessionModel.updated_at.desc(), ChatSessionModel.created_at.desc())
            .limit(max(1, min(limit, 100)))
            .offset(max(0, offset))
        )
        async with self._session_factory() as db:
            rows = (await db.scalars(stmt)).all()
            return [_to_session_record(item) for item in rows]

    async def create_session(
        self, *, owner_id: UUID, title: str, now: datetime
    ) -> ChatSessionRecord:
        model = ChatSessionModel(
            id=uuid4(),
            owner_id=owner_id,
            title=title.strip() or "New conversation",
            created_at=now,
            updated_at=now,
        )
        async with self._session_factory() as db:
            db.add(model)
            await db.commit()
            await db.refresh(model)
            return _to_session_record(model)

    async def get_session(self, *, owner_id: UUID, session_id: UUID) -> ChatSessionRecord | None:
        stmt = select(ChatSessionModel).where(
            ChatSessionModel.owner_id == owner_id,
            ChatSessionModel.id == session_id,
        )
        async with self._session_factory() as db:
            row = await db.scalar(stmt)
            return _to_session_record(row) if row is not None else None

    async def update_session_meta(
        self, *, owner_id: UUID, session_id: UUID, title: str | None, updated_at: datetime
    ) -> ChatSessionRecord | None:
        values: dict[str, object] = {"updated_at": updated_at}
        if title is not None:
            values["title"] = title
        stmt = (
            update(ChatSessionModel)
            .where(ChatSessionModel.owner_id == owner_id, ChatSessionModel.id == session_id)
            .values(**values)
            .returning(ChatSessionModel)
        )
        async with self._session_factory() as db:
            row = await db.scalar(stmt)
            await db.commit()
            return _to_session_record(row) if row is not None else None

    async def delete_session(self, *, owner_id: UUID, session_id: UUID) -> bool:
        stmt = (
            delete(ChatSessionModel)
            .where(ChatSessionModel.owner_id == owner_id, ChatSessionModel.id == session_id)
            .returning(ChatSessionModel.id)
        )
        async with self._session_factory() as db:
            deleted_id = await db.scalar(stmt)
            await db.commit()
            return deleted_id is not None

    async def list_messages(
        self, *, owner_id: UUID, session_id: UUID, limit: int = 200
    ) -> list[ChatMessageRecord]:
        stmt = (
            select(ChatMessageModel)
            .where(
                ChatMessageModel.owner_id == owner_id,
                ChatMessageModel.session_id == session_id,
            )
            .order_by(ChatMessageModel.created_at.asc(), ChatMessageModel.id.asc())
            .limit(max(1, min(limit, 500)))
        )
        async with self._session_factory() as db:
            rows = (await db.scalars(stmt)).all()
            return [_to_message_record(item) for item in rows]

    async def append_message(
        self,
        *,
        owner_id: UUID,
        session_id: UUID,
        role: ChatRole,
        content: str,
        evidence: Sequence[Mapping[str, object]],
        metadata: Mapping[str, object],
        now: datetime,
    ) -> ChatMessageRecord:
        model = ChatMessageModel(
            id=uuid4(),
            session_id=session_id,
            owner_id=owner_id,
            role=role,
            content=content,
            evidence_json=[dict(item) for item in evidence],
            metadata_json=cast(dict[str, object], dict(metadata)),
            created_at=now,
        )
        async with self._session_factory() as db:
            db.add(model)
            await db.execute(
                update(ChatSessionModel)
                .where(
                    ChatSessionModel.owner_id == owner_id,
                    ChatSessionModel.id == session_id,
                )
                .values(updated_at=now)
            )
            await db.commit()
            await db.refresh(model)
            return _to_message_record(model)


class InMemoryFallbackChatRepository:
    """Process-local in-memory `ChatRepository` used only when DB is mocked without SQL."""

    def __init__(self) -> None:
        self.sessions: dict[UUID, ChatSessionRecord] = {}
        self.messages: dict[UUID, list[ChatMessageRecord]] = {}

    async def list_sessions(
        self, *, owner_id: UUID, limit: int = 50, offset: int = 0
    ) -> list[ChatSessionRecord]:
        owned = [s for s in self.sessions.values() if s.owner_id == owner_id]
        owned.sort(key=lambda s: (s.updated_at, s.created_at), reverse=True)
        return owned[offset : offset + limit]

    async def create_session(
        self, *, owner_id: UUID, title: str, now: datetime
    ) -> ChatSessionRecord:
        record = ChatSessionRecord(
            id=uuid4(),
            owner_id=owner_id,
            title=title.strip() or "New conversation",
            created_at=now,
            updated_at=now,
        )
        self.sessions[record.id] = record
        self.messages[record.id] = []
        return record

    async def get_session(self, *, owner_id: UUID, session_id: UUID) -> ChatSessionRecord | None:
        rec = self.sessions.get(session_id)
        return rec if rec is not None and rec.owner_id == owner_id else None

    async def update_session_meta(
        self, *, owner_id: UUID, session_id: UUID, title: str | None, updated_at: datetime
    ) -> ChatSessionRecord | None:
        rec = await self.get_session(owner_id=owner_id, session_id=session_id)
        if rec is None:
            return None
        updated = ChatSessionRecord(
            id=rec.id,
            owner_id=rec.owner_id,
            title=title if title is not None else rec.title,
            created_at=rec.created_at,
            updated_at=updated_at,
        )
        self.sessions[session_id] = updated
        return updated

    async def delete_session(self, *, owner_id: UUID, session_id: UUID) -> bool:
        rec = await self.get_session(owner_id=owner_id, session_id=session_id)
        if rec is None:
            return False
        self.sessions.pop(session_id, None)
        self.messages.pop(session_id, None)
        return True

    async def list_messages(
        self, *, owner_id: UUID, session_id: UUID, limit: int = 200
    ) -> list[ChatMessageRecord]:
        msgs = [m for m in self.messages.get(session_id, []) if m.owner_id == owner_id]
        return msgs[:limit]

    async def append_message(
        self,
        *,
        owner_id: UUID,
        session_id: UUID,
        role: ChatRole,
        content: str,
        evidence: Sequence[Mapping[str, object]],
        metadata: Mapping[str, object],
        now: datetime,
    ) -> ChatMessageRecord:
        msg = ChatMessageRecord(
            id=uuid4(),
            session_id=session_id,
            owner_id=owner_id,
            role=role,
            content=content,
            evidence=tuple(dict(item) for item in evidence),
            metadata=dict(metadata),
            created_at=now,
        )
        self.messages.setdefault(session_id, []).append(msg)
        await self.update_session_meta(
            owner_id=owner_id, session_id=session_id, title=None, updated_at=now
        )
        return msg
