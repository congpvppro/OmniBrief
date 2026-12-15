"""Pydantic HTTP request and response contracts owned by the `cv` module."""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.modules.cv.domain import MAX_CV_CHARS, MasterCvRecord, TailoredCvRecord


class UpsertMasterCvRequest(BaseModel):
    """Owner request to save or replace Master CV via Markdown or plain text."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="Master CV", min_length=1, max_length=200)
    content_markdown: str = Field(min_length=1, max_length=MAX_CV_CHARS)
    source_format: Literal["markdown", "text"] = "markdown"
    source_filename: str | None = Field(default=None, max_length=255)


class MasterCvResponse(BaseModel):
    """Serialized Master CV response."""

    id: UUID
    title: str
    content_markdown: str
    source_format: Literal["markdown", "text", "pdf"]
    source_filename: str | None
    content_hash: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, record: MasterCvRecord) -> MasterCvResponse:
        return cls(
            id=record.id,
            title=record.title,
            content_markdown=record.content_markdown,
            source_format=record.source_format,
            source_filename=record.source_filename,
            content_hash=record.content_hash,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


class MasterCvLookupResponse(BaseModel):
    """Response for `GET /api/v1/cv/master` allowing null when not created yet."""

    master_cv: MasterCvResponse | None


class TailoredCvDiffResponse(BaseModel):
    """Structured explanation of a single Tailored CV modification."""

    section: str
    change_type: Literal["reworded", "reordered", "emphasized", "condensed", "added_confirmed"]
    before: str
    after: str
    rationale: str
    grounded_in: Literal["master_cv", "owner_confirmed"]


class TailoredCvResponse(BaseModel):
    """Serialized Job-specific Tailored CV snapshot."""

    id: UUID
    job_posting_id: UUID
    master_cv_id: UUID
    master_cv_hash: str
    job_title: str
    company: str
    tailored_markdown: str
    diffs: list[TailoredCvDiffResponse]
    match_summary: dict[str, object]
    confirmed_facts: list[str]
    created_at: datetime | None
    updated_at: datetime | None

    @classmethod
    def from_record(cls, record: TailoredCvRecord) -> TailoredCvResponse:
        return cls(
            id=record.id,
            job_posting_id=record.job_posting_id,
            master_cv_id=record.master_cv_id,
            master_cv_hash=record.master_cv_hash,
            job_title=record.job_title,
            company=record.company,
            tailored_markdown=record.tailored_markdown,
            diffs=[
                TailoredCvDiffResponse(
                    section=item.section,
                    change_type=item.change_type,
                    before=item.before,
                    after=item.after,
                    rationale=item.rationale,
                    grounded_in=item.grounded_in,
                )
                for item in record.diffs
            ],
            match_summary=dict(record.match_summary),
            confirmed_facts=list(record.confirmed_facts),
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


class TailoredCvListResponse(BaseModel):
    """Paginated list of Tailored CVs."""

    items: list[TailoredCvResponse]
