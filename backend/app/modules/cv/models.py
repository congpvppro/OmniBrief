"""SQLAlchemy 2.x ORM models owned strictly by the `cv` module."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    desc,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base


class MasterCvModel(Base):
    """Persisted authoritative Master CV (at most one row per `owner_id`)."""

    __tablename__ = "master_cvs"
    __table_args__ = (
        UniqueConstraint("owner_id", name="uq_master_cvs_owner_id"),
        CheckConstraint(
            "source_format IN ('markdown', 'text', 'pdf')",
            name="ck_master_cvs_source_format",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False, default="Master CV")
    content_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    source_format: Mapped[str] = mapped_column(String(16), nullable=False, default="markdown")
    source_filename: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TailoredCvModel(Base):
    """Persisted Job-specific Tailored CV snapshot referencing a Master CV version."""

    __tablename__ = "tailored_cvs"
    __table_args__ = (
        Index(
            "ix_tailored_cvs_owner_job_updated",
            "owner_id",
            "job_posting_id",
            desc("updated_at"),
        ),
        Index(
            "ix_tailored_cvs_owner_updated",
            "owner_id",
            desc("updated_at"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    job_posting_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("job_postings.id", ondelete="CASCADE"),
        nullable=False,
    )
    master_cv_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("master_cvs.id", ondelete="CASCADE"),
        nullable=False,
    )
    master_cv_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    job_title: Mapped[str] = mapped_column(Text, nullable=False)
    company: Mapped[str] = mapped_column(Text, nullable=False)
    tailored_markdown: Mapped[str] = mapped_column(Text, nullable=False)
    diffs_json: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    match_summary_json: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    confirmed_facts_json: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
