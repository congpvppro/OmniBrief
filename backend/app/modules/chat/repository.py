"""SQLAlchemy async repository owned strictly by the `chat` module (`BE-03`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.modules.chat.domain import (
    ApprovalClaimOutcome,
    ApprovalStatus,
    ChatMessageRecord,
    ChatRole,
    ChatSessionRecord,
    PendingApprovalRecord,
)
from app.modules.chat.models import ChatMessageModel, ChatSessionModel, PendingApprovalModel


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


def _to_approval_record(row: PendingApprovalModel) -> PendingApprovalRecord:
    return PendingApprovalRecord(
        id=row.id,
        owner_id=row.owner_id,
        session_id=row.session_id,
        run_id=row.run_id,
        thread_id=row.thread_id,
        tool_name=row.tool_name,
        args=dict(row.args_json or {}),
        args_hash=row.args_hash,
        preview=dict(row.preview_json or {}),
        target_version=row.target_version,
        idempotency_key=row.idempotency_key,
        status=cast(ApprovalStatus, row.status),
        expires_at=row.expires_at,
        decided_at=row.decided_at,
        executed_at=row.executed_at,
        execution_result=(
            dict(row.execution_result_json) if row.execution_result_json is not None else None
        ),
        error_detail=row.error_detail,
        created_at=row.created_at,
        updated_at=row.updated_at,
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

    async def create_or_get_pending_approval(
        self,
        *,
        owner_id: UUID,
        session_id: UUID,
        run_id: str,
        thread_id: str,
        tool_name: str,
        args: Mapping[str, object],
        args_hash: str,
        preview: Mapping[str, object],
        target_version: str | None,
        idempotency_key: str,
        expires_at: datetime,
        now: datetime,
    ) -> PendingApprovalRecord:
        async with self._session_factory() as db:
            stmt = (
                pg_insert(PendingApprovalModel)
                .values(
                    id=uuid4(),
                    owner_id=owner_id,
                    session_id=session_id,
                    run_id=run_id,
                    thread_id=thread_id,
                    tool_name=tool_name,
                    args_json=dict(args),
                    args_hash=args_hash,
                    preview_json=dict(preview),
                    target_version=target_version,
                    idempotency_key=idempotency_key,
                    status="pending",
                    expires_at=expires_at,
                    created_at=now,
                    updated_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=["owner_id", "idempotency_key"],
                )
            )
            await db.execute(stmt)
            await db.commit()
            existing = await db.scalar(
                select(PendingApprovalModel).where(
                    PendingApprovalModel.owner_id == owner_id,
                    PendingApprovalModel.idempotency_key == idempotency_key,
                )
            )
            assert existing is not None
            return _to_approval_record(existing)

    async def get_approval(
        self, *, owner_id: UUID, approval_id: UUID
    ) -> PendingApprovalRecord | None:
        async with self._session_factory() as db:
            row = await db.scalar(
                select(PendingApprovalModel).where(
                    PendingApprovalModel.owner_id == owner_id,
                    PendingApprovalModel.id == approval_id,
                )
            )
            return _to_approval_record(row) if row is not None else None

    async def get_approval_by_idempotency_key(
        self, *, owner_id: UUID, idempotency_key: str
    ) -> PendingApprovalRecord | None:
        async with self._session_factory() as db:
            row = await db.scalar(
                select(PendingApprovalModel).where(
                    PendingApprovalModel.owner_id == owner_id,
                    PendingApprovalModel.idempotency_key == idempotency_key,
                )
            )
            return _to_approval_record(row) if row is not None else None

    async def list_approvals(
        self,
        *,
        owner_id: UUID,
        session_id: UUID | None = None,
        status: ApprovalStatus | None = None,
        limit: int = 50,
    ) -> list[PendingApprovalRecord]:
        stmt = select(PendingApprovalModel).where(PendingApprovalModel.owner_id == owner_id)
        if session_id is not None:
            stmt = stmt.where(PendingApprovalModel.session_id == session_id)
        if status is not None:
            stmt = stmt.where(PendingApprovalModel.status == status)
        stmt = stmt.order_by(PendingApprovalModel.created_at.desc()).limit(max(1, min(limit, 100)))
        async with self._session_factory() as db:
            rows = (await db.scalars(stmt)).all()
            return [_to_approval_record(item) for item in rows]

    async def claim_approval_for_execution(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        expected_args_hash: str,
        now: datetime,
    ) -> ApprovalClaimOutcome | None:
        async with self._session_factory() as db:
            current = await db.scalar(
                select(PendingApprovalModel).where(
                    PendingApprovalModel.owner_id == owner_id,
                    PendingApprovalModel.id == approval_id,
                )
            )
            if current is None:
                return None
            if current.status != "pending":
                return ApprovalClaimOutcome(
                    approval=_to_approval_record(current),
                    should_execute=False,
                    reason=f"Approval is already `{current.status}`.",
                )
            if current.expires_at <= now:
                expired_row = await db.scalar(
                    update(PendingApprovalModel)
                    .where(
                        PendingApprovalModel.owner_id == owner_id,
                        PendingApprovalModel.id == approval_id,
                        PendingApprovalModel.status == "pending",
                    )
                    .values(status="expired", updated_at=now)
                    .returning(PendingApprovalModel)
                )
                await db.commit()
                rec = _to_approval_record(expired_row if expired_row is not None else current)
                return ApprovalClaimOutcome(
                    approval=rec,
                    should_execute=False,
                    reason="Approval Request expired.",
                )
            if current.args_hash != expected_args_hash:
                return ApprovalClaimOutcome(
                    approval=_to_approval_record(current),
                    should_execute=False,
                    reason="args_hash_mismatch",
                )

            claimed = await db.scalar(
                update(PendingApprovalModel)
                .where(
                    PendingApprovalModel.owner_id == owner_id,
                    PendingApprovalModel.id == approval_id,
                    PendingApprovalModel.status == "pending",
                    PendingApprovalModel.expires_at > now,
                    PendingApprovalModel.args_hash == expected_args_hash,
                )
                .values(status="approved", decided_at=now, updated_at=now)
                .returning(PendingApprovalModel)
            )
            await db.commit()
            if claimed is not None:
                return ApprovalClaimOutcome(
                    approval=_to_approval_record(claimed), should_execute=True
                )

            latest = await db.scalar(
                select(PendingApprovalModel).where(
                    PendingApprovalModel.owner_id == owner_id,
                    PendingApprovalModel.id == approval_id,
                )
            )
            assert latest is not None
            return ApprovalClaimOutcome(
                approval=_to_approval_record(latest),
                should_execute=False,
                reason=f"Approval concurrently transitioned to `{latest.status}`.",
            )

    async def mark_approval_executed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        result: Mapping[str, object],
        now: datetime,
    ) -> PendingApprovalRecord | None:
        async with self._session_factory() as db:
            row = await db.scalar(
                update(PendingApprovalModel)
                .where(
                    PendingApprovalModel.owner_id == owner_id,
                    PendingApprovalModel.id == approval_id,
                )
                .values(
                    status="executed",
                    executed_at=now,
                    execution_result_json=dict(result),
                    error_detail=None,
                    updated_at=now,
                )
                .returning(PendingApprovalModel)
            )
            await db.commit()
            return _to_approval_record(row) if row is not None else None

    async def mark_approval_failed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        error_detail: str,
        now: datetime,
    ) -> PendingApprovalRecord | None:
        async with self._session_factory() as db:
            row = await db.scalar(
                update(PendingApprovalModel)
                .where(
                    PendingApprovalModel.owner_id == owner_id,
                    PendingApprovalModel.id == approval_id,
                )
                .values(
                    status="failed",
                    error_detail=error_detail[:500],
                    updated_at=now,
                )
                .returning(PendingApprovalModel)
            )
            await db.commit()
            return _to_approval_record(row) if row is not None else None

    async def mark_approval_rejected(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        reason: str,
        now: datetime,
    ) -> PendingApprovalRecord | None:
        async with self._session_factory() as db:
            row = await db.scalar(
                update(PendingApprovalModel)
                .where(
                    PendingApprovalModel.owner_id == owner_id,
                    PendingApprovalModel.id == approval_id,
                    PendingApprovalModel.status == "pending",
                )
                .values(
                    status="rejected",
                    decided_at=now,
                    error_detail=reason[:500] if reason else None,
                    updated_at=now,
                )
                .returning(PendingApprovalModel)
            )
            await db.commit()
            return _to_approval_record(row) if row is not None else None

    async def mark_approval_expired(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        now: datetime,
    ) -> PendingApprovalRecord | None:
        async with self._session_factory() as db:
            row = await db.scalar(
                update(PendingApprovalModel)
                .where(
                    PendingApprovalModel.owner_id == owner_id,
                    PendingApprovalModel.id == approval_id,
                    PendingApprovalModel.status == "pending",
                )
                .values(status="expired", updated_at=now)
                .returning(PendingApprovalModel)
            )
            await db.commit()
            return _to_approval_record(row) if row is not None else None


class InMemoryFallbackChatRepository:
    """Process-local in-memory `ChatRepository` used only when DB is mocked without SQL."""

    def __init__(self) -> None:
        self.sessions: dict[UUID, ChatSessionRecord] = {}
        self.messages: dict[UUID, list[ChatMessageRecord]] = {}
        self.approvals: dict[UUID, PendingApprovalRecord] = {}
        self._approvals_by_idem: dict[tuple[UUID, str], UUID] = {}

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

    async def create_or_get_pending_approval(
        self,
        *,
        owner_id: UUID,
        session_id: UUID,
        run_id: str,
        thread_id: str,
        tool_name: str,
        args: Mapping[str, object],
        args_hash: str,
        preview: Mapping[str, object],
        target_version: str | None,
        idempotency_key: str,
        expires_at: datetime,
        now: datetime,
    ) -> PendingApprovalRecord:
        existing_id = self._approvals_by_idem.get((owner_id, idempotency_key))
        if existing_id is not None and existing_id in self.approvals:
            return self.approvals[existing_id]
        rec = PendingApprovalRecord(
            id=uuid4(),
            owner_id=owner_id,
            session_id=session_id,
            run_id=run_id,
            thread_id=thread_id,
            tool_name=tool_name,
            args=dict(args),
            args_hash=args_hash,
            preview=dict(preview),
            target_version=target_version,
            idempotency_key=idempotency_key,
            status="pending",
            expires_at=expires_at,
            created_at=now,
            updated_at=now,
        )
        self.approvals[rec.id] = rec
        self._approvals_by_idem[(owner_id, idempotency_key)] = rec.id
        return rec

    async def get_approval(
        self, *, owner_id: UUID, approval_id: UUID
    ) -> PendingApprovalRecord | None:
        rec = self.approvals.get(approval_id)
        return rec if rec is not None and rec.owner_id == owner_id else None

    async def get_approval_by_idempotency_key(
        self, *, owner_id: UUID, idempotency_key: str
    ) -> PendingApprovalRecord | None:
        existing_id = self._approvals_by_idem.get((owner_id, idempotency_key))
        if existing_id is None:
            return None
        return self.approvals.get(existing_id)

    async def list_approvals(
        self,
        *,
        owner_id: UUID,
        session_id: UUID | None = None,
        status: ApprovalStatus | None = None,
        limit: int = 50,
    ) -> list[PendingApprovalRecord]:
        rows = [item for item in self.approvals.values() if item.owner_id == owner_id]
        if session_id is not None:
            rows = [item for item in rows if item.session_id == session_id]
        if status is not None:
            rows = [item for item in rows if item.status == status]
        rows.sort(key=lambda item: item.created_at, reverse=True)
        return rows[: max(1, min(limit, 100))]

    async def claim_approval_for_execution(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        expected_args_hash: str,
        now: datetime,
    ) -> ApprovalClaimOutcome | None:
        rec = await self.get_approval(owner_id=owner_id, approval_id=approval_id)
        if rec is None:
            return None
        if rec.status != "pending":
            return ApprovalClaimOutcome(
                approval=rec,
                should_execute=False,
                reason=f"Approval is already `{rec.status}`.",
            )
        if rec.expires_at <= now:
            expired = await self.mark_approval_expired(
                owner_id=owner_id, approval_id=approval_id, now=now
            )
            return ApprovalClaimOutcome(
                approval=expired or rec,
                should_execute=False,
                reason="Approval Request expired.",
            )
        if rec.args_hash != expected_args_hash:
            return ApprovalClaimOutcome(
                approval=rec,
                should_execute=False,
                reason="args_hash_mismatch",
            )
        approved = PendingApprovalRecord(
            id=rec.id,
            owner_id=rec.owner_id,
            session_id=rec.session_id,
            run_id=rec.run_id,
            thread_id=rec.thread_id,
            tool_name=rec.tool_name,
            args=dict(rec.args),
            args_hash=rec.args_hash,
            preview=dict(rec.preview),
            target_version=rec.target_version,
            idempotency_key=rec.idempotency_key,
            status="approved",
            expires_at=rec.expires_at,
            decided_at=now,
            executed_at=rec.executed_at,
            execution_result=rec.execution_result,
            error_detail=rec.error_detail,
            created_at=rec.created_at,
            updated_at=now,
        )
        self.approvals[approval_id] = approved
        return ApprovalClaimOutcome(approval=approved, should_execute=True)

    async def mark_approval_executed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        result: Mapping[str, object],
        now: datetime,
    ) -> PendingApprovalRecord | None:
        rec = await self.get_approval(owner_id=owner_id, approval_id=approval_id)
        if rec is None:
            return None
        updated = PendingApprovalRecord(
            id=rec.id,
            owner_id=rec.owner_id,
            session_id=rec.session_id,
            run_id=rec.run_id,
            thread_id=rec.thread_id,
            tool_name=rec.tool_name,
            args=dict(rec.args),
            args_hash=rec.args_hash,
            preview=dict(rec.preview),
            target_version=rec.target_version,
            idempotency_key=rec.idempotency_key,
            status="executed",
            expires_at=rec.expires_at,
            decided_at=rec.decided_at or now,
            executed_at=now,
            execution_result=dict(result),
            error_detail=None,
            created_at=rec.created_at,
            updated_at=now,
        )
        self.approvals[approval_id] = updated
        return updated

    async def mark_approval_failed(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        error_detail: str,
        now: datetime,
    ) -> PendingApprovalRecord | None:
        rec = await self.get_approval(owner_id=owner_id, approval_id=approval_id)
        if rec is None:
            return None
        updated = PendingApprovalRecord(
            id=rec.id,
            owner_id=rec.owner_id,
            session_id=rec.session_id,
            run_id=rec.run_id,
            thread_id=rec.thread_id,
            tool_name=rec.tool_name,
            args=dict(rec.args),
            args_hash=rec.args_hash,
            preview=dict(rec.preview),
            target_version=rec.target_version,
            idempotency_key=rec.idempotency_key,
            status="failed",
            expires_at=rec.expires_at,
            decided_at=rec.decided_at or now,
            executed_at=rec.executed_at,
            execution_result=rec.execution_result,
            error_detail=error_detail[:500],
            created_at=rec.created_at,
            updated_at=now,
        )
        self.approvals[approval_id] = updated
        return updated

    async def mark_approval_rejected(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        reason: str,
        now: datetime,
    ) -> PendingApprovalRecord | None:
        rec = await self.get_approval(owner_id=owner_id, approval_id=approval_id)
        if rec is None or rec.status != "pending":
            return rec
        updated = PendingApprovalRecord(
            id=rec.id,
            owner_id=rec.owner_id,
            session_id=rec.session_id,
            run_id=rec.run_id,
            thread_id=rec.thread_id,
            tool_name=rec.tool_name,
            args=dict(rec.args),
            args_hash=rec.args_hash,
            preview=dict(rec.preview),
            target_version=rec.target_version,
            idempotency_key=rec.idempotency_key,
            status="rejected",
            expires_at=rec.expires_at,
            decided_at=now,
            executed_at=rec.executed_at,
            execution_result=rec.execution_result,
            error_detail=reason[:500] if reason else None,
            created_at=rec.created_at,
            updated_at=now,
        )
        self.approvals[approval_id] = updated
        return updated

    async def mark_approval_expired(
        self,
        *,
        owner_id: UUID,
        approval_id: UUID,
        now: datetime,
    ) -> PendingApprovalRecord | None:
        rec = await self.get_approval(owner_id=owner_id, approval_id=approval_id)
        if rec is None or rec.status != "pending":
            return rec
        updated = PendingApprovalRecord(
            id=rec.id,
            owner_id=rec.owner_id,
            session_id=rec.session_id,
            run_id=rec.run_id,
            thread_id=rec.thread_id,
            tool_name=rec.tool_name,
            args=dict(rec.args),
            args_hash=rec.args_hash,
            preview=dict(rec.preview),
            target_version=rec.target_version,
            idempotency_key=rec.idempotency_key,
            status="expired",
            expires_at=rec.expires_at,
            decided_at=rec.decided_at,
            executed_at=rec.executed_at,
            execution_result=rec.execution_result,
            error_detail=rec.error_detail,
            created_at=rec.created_at,
            updated_at=now,
        )
        self.approvals[approval_id] = updated
        return updated
