"""Protocol ports owned by the `cv` module (`ARC-04`, `BE-03`)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.modules.cv.domain import (
    MasterCvRecord,
    SourceFormat,
    TailoredCvDiffItem,
    TailoredCvRecord,
)


class CvRepository(Protocol):
    """Persistence contract for `master_cvs` and `tailored_cvs` scoped by `owner_id`."""

    async def get_master_cv(self, *, owner_id: UUID) -> MasterCvRecord | None: ...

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
    ) -> MasterCvRecord: ...

    async def delete_master_cv(self, *, owner_id: UUID) -> bool: ...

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
    ) -> TailoredCvRecord: ...

    async def list_tailored_cvs(
        self,
        *,
        owner_id: UUID,
        job_posting_id: UUID | None = None,
        limit: int = 50,
    ) -> list[TailoredCvRecord]: ...

    async def get_tailored_cv(
        self, *, owner_id: UUID, tailored_cv_id: UUID
    ) -> TailoredCvRecord | None: ...

    async def delete_tailored_cv(self, *, owner_id: UUID, tailored_cv_id: UUID) -> bool: ...


class CvRagIndexerPort(Protocol):
    """Optional RAG indexing hook triggered when Master CV is updated or deleted."""

    async def index_master_cv(self, record: MasterCvRecord) -> None: ...

    async def delete_master_cv_chunks(self, *, owner_id: UUID, master_cv_id: UUID) -> None: ...
