"""Read-only-Master-CV cross-module facade and DTOs exposed by the `cv` module (`ARC-10`)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.core.actor import ActorContext
from app.modules.cv.domain import (
    DiffChangeType as DiffChangeType,
)
from app.modules.cv.domain import (
    GroundedSource as GroundedSource,
)
from app.modules.cv.domain import (
    MasterCvRecord,
    SourceFormat,
    TailoredCvDiffItem,
    TailoredCvRecord,
)
from app.modules.cv.errors import (
    MasterCvNotFoundError as MasterCvNotFoundError,
)
from app.modules.cv.errors import (
    TailoredCvNotFoundError,
)
from app.modules.cv.service import CvService


@dataclass(frozen=True)
class MasterCvDTO:
    """Public Master CV DTO exposed read-only to Assistant/chat adapters."""

    id: UUID
    title: str
    content_markdown: str
    source_format: SourceFormat
    source_filename: str | None
    content_hash: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class TailoredCvDiffDTO:
    """Structured explanation of a single edit made while tailoring a CV."""

    section: str
    change_type: DiffChangeType
    before: str
    after: str
    rationale: str
    grounded_in: GroundedSource = "master_cv"


@dataclass(frozen=True)
class TailoredCvDTO:
    """Public Tailored CV DTO exposed across modules."""

    id: UUID
    job_posting_id: UUID
    master_cv_id: UUID
    master_cv_hash: str
    job_title: str
    company: str
    tailored_markdown: str
    diffs: tuple[TailoredCvDiffDTO, ...] = ()
    match_summary: dict[str, object] = field(default_factory=dict)
    confirmed_facts: tuple[str, ...] = ()
    created_at: datetime | None = None
    updated_at: datetime | None = None


class CvFacade(Protocol):
    """Cross-module contract enforcing read-only Master CV access for Assistant (`ARC-04`)."""

    async def get_master_cv(self, *, actor: ActorContext) -> MasterCvDTO | None: ...

    async def save_tailored_cv(
        self,
        *,
        actor: ActorContext,
        job_posting_id: UUID,
        job_title: str,
        company: str,
        tailored_markdown: str,
        diffs: Sequence[TailoredCvDiffDTO],
        match_summary: dict[str, object],
        confirmed_facts: Sequence[str] = (),
    ) -> TailoredCvDTO: ...

    async def list_tailored_cvs(
        self,
        *,
        actor: ActorContext,
        job_posting_id: UUID | None = None,
        limit: int = 20,
    ) -> list[TailoredCvDTO]: ...

    async def get_tailored_cv(
        self, *, actor: ActorContext, tailored_cv_id: UUID
    ) -> TailoredCvDTO | None: ...


def _to_master_dto(record: MasterCvRecord) -> MasterCvDTO:
    return MasterCvDTO(
        id=record.id,
        title=record.title,
        content_markdown=record.content_markdown,
        source_format=record.source_format,
        source_filename=record.source_filename,
        content_hash=record.content_hash,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _to_tailored_dto(record: TailoredCvRecord) -> TailoredCvDTO:
    return TailoredCvDTO(
        id=record.id,
        job_posting_id=record.job_posting_id,
        master_cv_id=record.master_cv_id,
        master_cv_hash=record.master_cv_hash,
        job_title=record.job_title,
        company=record.company,
        tailored_markdown=record.tailored_markdown,
        diffs=tuple(
            TailoredCvDiffDTO(
                section=d.section,
                change_type=d.change_type,
                before=d.before,
                after=d.after,
                rationale=d.rationale,
                grounded_in=d.grounded_in,
            )
            for d in record.diffs
        ),
        match_summary=dict(record.match_summary),
        confirmed_facts=record.confirmed_facts,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


class CvPublicFacade:
    """In-process facade intentionally exposing only read-only Master CV + Tailored CV methods."""

    def __init__(self, service: CvService) -> None:
        self._service = service

    async def get_master_cv(self, *, actor: ActorContext) -> MasterCvDTO | None:
        record = await self._service.get_master_cv(actor=actor)
        return _to_master_dto(record) if record is not None else None

    async def save_tailored_cv(
        self,
        *,
        actor: ActorContext,
        job_posting_id: UUID,
        job_title: str,
        company: str,
        tailored_markdown: str,
        diffs: Sequence[TailoredCvDiffDTO],
        match_summary: dict[str, object],
        confirmed_facts: Sequence[str] = (),
    ) -> TailoredCvDTO:
        domain_diffs = [
            TailoredCvDiffItem(
                section=item.section,
                change_type=item.change_type,
                before=item.before,
                after=item.after,
                rationale=item.rationale,
                grounded_in=item.grounded_in,
            )
            for item in diffs
        ]
        saved = await self._service.save_tailored_cv(
            actor=actor,
            job_posting_id=job_posting_id,
            job_title=job_title,
            company=company,
            tailored_markdown=tailored_markdown,
            diffs=domain_diffs,
            match_summary=match_summary,
            confirmed_facts=confirmed_facts,
        )
        return _to_tailored_dto(saved)

    async def list_tailored_cvs(
        self,
        *,
        actor: ActorContext,
        job_posting_id: UUID | None = None,
        limit: int = 20,
    ) -> list[TailoredCvDTO]:
        rows = await self._service.list_tailored_cvs(
            actor=actor,
            job_posting_id=job_posting_id,
            limit=limit,
        )
        return [_to_tailored_dto(row) for row in rows]

    async def get_tailored_cv(
        self, *, actor: ActorContext, tailored_cv_id: UUID
    ) -> TailoredCvDTO | None:
        try:
            row = await self._service.get_tailored_cv(actor=actor, tailored_cv_id=tailored_cv_id)
        except TailoredCvNotFoundError:
            return None
        return _to_tailored_dto(row)
