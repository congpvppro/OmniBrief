"""SQLAlchemy and in-memory repositories owned by the `cv` module (`BE-03`)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.modules.cv.domain import (
    DiffChangeType,
    GroundedSource,
    MasterCvRecord,
    SourceFormat,
    TailoredCvDiffItem,
    TailoredCvRecord,
)
from app.modules.cv.models import MasterCvModel, TailoredCvModel

_VALID_FORMATS = {"markdown", "text", "pdf"}
_VALID_CHANGE_TYPES = {"reworded", "reordered", "emphasized", "condensed", "added_confirmed"}
_VALID_GROUNDED_IN = {"master_cv", "owner_confirmed"}


def _to_source_format(raw: str) -> SourceFormat:
    val = raw.strip().lower()
    return cast(SourceFormat, val if val in _VALID_FORMATS else "markdown")


def _to_diff_item(raw: dict[str, object]) -> TailoredCvDiffItem:
    raw_change = str(raw.get("change_type", "reworded")).strip().lower()
    change_type = cast(
        DiffChangeType,
        raw_change if raw_change in _VALID_CHANGE_TYPES else "reworded",
    )
    raw_grounded = str(raw.get("grounded_in", "master_cv")).strip().lower()
    grounded_in = cast(
        GroundedSource,
        raw_grounded if raw_grounded in _VALID_GROUNDED_IN else "master_cv",
    )
    return TailoredCvDiffItem(
        section=str(raw.get("section", "General")),
        change_type=change_type,
        before=str(raw.get("before", "")),
        after=str(raw.get("after", "")),
        rationale=str(raw.get("rationale", "")),
        grounded_in=grounded_in,
    )


def _diff_to_json(item: TailoredCvDiffItem) -> dict[str, object]:
    return {
        "section": item.section,
        "change_type": item.change_type,
        "before": item.before,
        "after": item.after,
        "rationale": item.rationale,
        "grounded_in": item.grounded_in,
    }


def _to_master_record(row: MasterCvModel) -> MasterCvRecord:
    return MasterCvRecord(
        id=row.id,
        owner_id=row.owner_id,
        title=row.title,
        content_markdown=row.content_markdown,
        source_format=_to_source_format(row.source_format),
        source_filename=row.source_filename,
        content_hash=row.content_hash,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_tailored_record(row: TailoredCvModel) -> TailoredCvRecord:
    return TailoredCvRecord(
        id=row.id,
        owner_id=row.owner_id,
        job_posting_id=row.job_posting_id,
        master_cv_id=row.master_cv_id,
        master_cv_hash=row.master_cv_hash,
        job_title=row.job_title,
        company=row.company,
        tailored_markdown=row.tailored_markdown,
        diffs=tuple(_to_diff_item(item) for item in (row.diffs_json or ())),
        match_summary=dict(row.match_summary_json or {}),
        confirmed_facts=tuple(str(item) for item in (row.confirmed_facts_json or ())),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class SqlCvRepository:
    """PostgreSQL-backed `CvRepository` enforcing strict `owner_id` scoping."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def get_master_cv(self, *, owner_id: UUID) -> MasterCvRecord | None:
        stmt = select(MasterCvModel).where(MasterCvModel.owner_id == owner_id)
        async with self._session_factory() as db:
            row = await db.scalar(stmt)
            return _to_master_record(row) if row is not None else None

    async def upsert_master_cv(
        self,
        *,
        owner_id: UUID,
        title: str,
        content_markdown: str,
        source_format: SourceFormat,
        source_filename: str | None,
        content_hash: str,
        now: datetime,
    ) -> MasterCvRecord:
        stmt = select(MasterCvModel).where(MasterCvModel.owner_id == owner_id)
        async with self._session_factory() as db:
            existing = await db.scalar(stmt)
            if existing is None:
                model = MasterCvModel(
                    id=uuid4(),
                    owner_id=owner_id,
                    title=title,
                    content_markdown=content_markdown,
                    source_format=source_format,
                    source_filename=source_filename,
                    content_hash=content_hash,
                    created_at=now,
                    updated_at=now,
                )
                db.add(model)
                await db.commit()
                await db.refresh(model)
                return _to_master_record(model)

            existing.title = title
            existing.content_markdown = content_markdown
            existing.source_format = source_format
            existing.source_filename = source_filename
            existing.content_hash = content_hash
            existing.updated_at = now
            await db.commit()
            await db.refresh(existing)
            return _to_master_record(existing)

    async def delete_master_cv(self, *, owner_id: UUID) -> bool:
        stmt = (
            delete(MasterCvModel)
            .where(MasterCvModel.owner_id == owner_id)
            .returning(MasterCvModel.id)
        )
        async with self._session_factory() as db:
            deleted_id = await db.scalar(stmt)
            await db.commit()
            return deleted_id is not None

    async def create_tailored_cv(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID,
        master_cv_id: UUID,
        master_cv_hash: str,
        job_title: str,
        company: str,
        tailored_markdown: str,
        diffs: Sequence[TailoredCvDiffItem],
        match_summary: dict[str, object],
        confirmed_facts: Sequence[str],
        now: datetime,
    ) -> TailoredCvRecord:
        model = TailoredCvModel(
            id=uuid4(),
            owner_id=owner_id,
            job_posting_id=job_posting_id,
            master_cv_id=master_cv_id,
            master_cv_hash=master_cv_hash,
            job_title=job_title,
            company=company,
            tailored_markdown=tailored_markdown,
            diffs_json=[_diff_to_json(item) for item in diffs],
            match_summary_json=dict(match_summary),
            confirmed_facts_json=[str(f) for f in confirmed_facts],
            created_at=now,
            updated_at=now,
        )
        async with self._session_factory() as db:
            db.add(model)
            await db.commit()
            await db.refresh(model)
            return _to_tailored_record(model)

    async def list_tailored_cvs(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID | None = None,
        limit: int = 50,
    ) -> list[TailoredCvRecord]:
        stmt = select(TailoredCvModel).where(TailoredCvModel.owner_id == owner_id)
        if job_posting_id is not None:
            stmt = stmt.where(TailoredCvModel.job_posting_id == job_posting_id)
        stmt = stmt.order_by(TailoredCvModel.updated_at.desc()).limit(max(1, min(limit, 100)))
        async with self._session_factory() as db:
            rows = (await db.scalars(stmt)).all()
            return [_to_tailored_record(row) for row in rows]

    async def get_tailored_cv(
        self, *, owner_id: UUID, tailored_cv_id: UUID
    ) -> TailoredCvRecord | None:
        stmt = select(TailoredCvModel).where(
            TailoredCvModel.owner_id == owner_id,
            TailoredCvModel.id == tailored_cv_id,
        )
        async with self._session_factory() as db:
            row = await db.scalar(stmt)
            return _to_tailored_record(row) if row is not None else None

    async def delete_tailored_cv(self, *, owner_id: UUID, tailored_cv_id: UUID) -> bool:
        stmt = (
            delete(TailoredCvModel)
            .where(
                TailoredCvModel.owner_id == owner_id,
                TailoredCvModel.id == tailored_cv_id,
            )
            .returning(TailoredCvModel.id)
        )
        async with self._session_factory() as db:
            deleted_id = await db.scalar(stmt)
            await db.commit()
            return deleted_id is not None


class InMemoryCvRepository:
    """Thread-safe in-memory `CvRepository` used for unit, API, and Playwright E2E tests."""

    def __init__(self) -> None:
        self.master_cvs: dict[UUID, MasterCvRecord] = {}
        self.tailored_cvs: dict[UUID, TailoredCvRecord] = {}

    async def get_master_cv(self, *, owner_id: UUID) -> MasterCvRecord | None:
        return self.master_cvs.get(owner_id)

    async def upsert_master_cv(
        self,
        *,
        owner_id: UUID,
        title: str,
        content_markdown: str,
        source_format: SourceFormat,
        source_filename: str | None,
        content_hash: str,
        now: datetime,
    ) -> MasterCvRecord:
        existing = self.master_cvs.get(owner_id)
        record = MasterCvRecord(
            id=existing.id if existing is not None else uuid4(),
            owner_id=owner_id,
            title=title,
            content_markdown=content_markdown,
            source_format=source_format,
            source_filename=source_filename,
            content_hash=content_hash,
            created_at=existing.created_at if existing is not None else now,
            updated_at=now,
        )
        self.master_cvs[owner_id] = record
        return record

    async def delete_master_cv(self, *, owner_id: UUID) -> bool:
        removed = self.master_cvs.pop(owner_id, None)
        if removed is None:
            return False
        for tid in [
            k
            for k, row in self.tailored_cvs.items()
            if row.owner_id == owner_id and row.master_cv_id == removed.id
        ]:
            self.tailored_cvs.pop(tid, None)
        return True

    async def create_tailored_cv(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID,
        master_cv_id: UUID,
        master_cv_hash: str,
        job_title: str,
        company: str,
        tailored_markdown: str,
        diffs: Sequence[TailoredCvDiffItem],
        match_summary: dict[str, object],
        confirmed_facts: Sequence[str],
        now: datetime,
    ) -> TailoredCvRecord:
        record = TailoredCvRecord(
            id=uuid4(),
            owner_id=owner_id,
            job_posting_id=job_posting_id,
            master_cv_id=master_cv_id,
            master_cv_hash=master_cv_hash,
            job_title=job_title,
            company=company,
            tailored_markdown=tailored_markdown,
            diffs=tuple(diffs),
            match_summary=dict(match_summary),
            confirmed_facts=tuple(confirmed_facts),
            created_at=now,
            updated_at=now,
        )
        self.tailored_cvs[record.id] = record
        return record

    async def list_tailored_cvs(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID | None = None,
        limit: int = 50,
    ) -> list[TailoredCvRecord]:
        rows = [
            row
            for row in self.tailored_cvs.values()
            if row.owner_id == owner_id
            and (job_posting_id is None or row.job_posting_id == job_posting_id)
        ]
        rows.sort(key=lambda r: r.updated_at or datetime.min.replace(tzinfo=UTC), reverse=True)
        return rows[: max(1, min(limit, 100))]

    async def get_tailored_cv(
        self, *, owner_id: UUID, tailored_cv_id: UUID
    ) -> TailoredCvRecord | None:
        row = self.tailored_cvs.get(tailored_cv_id)
        if row is None or row.owner_id != owner_id:
            return None
        return row

    async def delete_tailored_cv(self, *, owner_id: UUID, tailored_cv_id: UUID) -> bool:
        row = self.tailored_cvs.get(tailored_cv_id)
        if row is None or row.owner_id != owner_id:
            return False
        self.tailored_cvs.pop(tailored_cv_id, None)
        return True
