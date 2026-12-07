"""SQLAlchemy 2.x persistence models owned strictly by the `jobs` module."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    desc,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base


class JobWatchModel(Base):
    """Saved Job Watch configuration scoped by Owner."""

    __tablename__ = "job_watches"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    keywords: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    country: Mapped[str] = mapped_column(String(64), nullable=False, default="Vietnam")
    include_remote: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enabled_boards: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    ats_urls: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    results_per_board: Mapped[int] = mapped_column(Integer, nullable=False, default=25)
    max_age_days: Mapped[int] = mapped_column(Integer, nullable=False, default=21)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_job_watches_owner_enabled", "owner_id", "is_enabled"),)


class JobPostingModel(Base):
    """Normalized, deduplicated, and classified Job Posting owned by `jobs`."""

    __tablename__ = "job_postings"
    __table_args__ = (
        UniqueConstraint(
            "owner_id",
            "canonical_url_hash",
            name="uq_job_postings_owner_canonical_url_hash",
        ),
        CheckConstraint(
            "status IN ('new', 'saved', 'applied', 'ignored')",
            name="ck_job_postings_status",
        ),
        CheckConstraint(
            "work_mode IN ('remote', 'hybrid', 'onsite', 'unknown')",
            name="ck_job_postings_work_mode",
        ),
        CheckConstraint(
            "seniority IN ('intern', 'junior', 'mid', 'senior', 'staff_lead', 'unknown')",
            name="ck_job_postings_seniority",
        ),
        CheckConstraint(
            "employment_type IN ('full_time', 'part_time', 'contract', 'internship', 'unknown')",
            name="ck_job_postings_employment_type",
        ),
        Index(
            "ix_job_postings_owner_feed",
            "owner_id",
            "status",
            "is_expired",
            desc("posted_at"),
        ),
        Index("ix_job_postings_owner_dedup", "owner_id", "dedup_fingerprint"),
        Index("ix_job_postings_owner_facets", "owner_id", "role_category", "work_mode"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    primary_board: Mapped[str] = mapped_column(String(32), nullable=False)
    external_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    apply_url: Mapped[str] = mapped_column(Text, nullable=False)
    canonical_url_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    dedup_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    company: Mapped[str] = mapped_column(Text, nullable=False)
    company_normalized: Mapped[str] = mapped_column(Text, nullable=False)
    location_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    country: Mapped[str | None] = mapped_column(String(64), nullable=True)
    city: Mapped[str | None] = mapped_column(String(128), nullable=True)
    role_category: Mapped[str] = mapped_column(String(32), nullable=False, default="other")
    work_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    seniority: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    employment_type: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    salary_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    salary_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    salary_currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    salary_interval: Mapped[str | None] = mapped_column(String(16), nullable=True)
    salary_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_tags: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    labels: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    skills: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, default=list)
    description_clean: Mapped[str] = mapped_column(Text, nullable=False, default="")
    seen_sources: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
    )
    raw_metadata_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="new")
    is_expired: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class JobSyncRunModel(Base):
    """Durable background/manual job scan execution record with single-run locking."""

    __tablename__ = "job_sync_runs"
    __table_args__ = (
        CheckConstraint(
            "trigger_type IN ('manual', 'onboarding', 'scheduled')",
            name="ck_job_sync_runs_trigger_type",
        ),
        CheckConstraint(
            "status IN ('running', 'completed', 'partial', 'failed')",
            name="ck_job_sync_runs_status",
        ),
        Index(
            "uq_job_sync_runs_owner_running",
            "owner_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
        Index("ix_job_sync_runs_owner_started", "owner_id", desc("started_at")),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    trigger_type: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    boards_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    boards_completed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fetched_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inserted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deduped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pruned_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    board_results_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
