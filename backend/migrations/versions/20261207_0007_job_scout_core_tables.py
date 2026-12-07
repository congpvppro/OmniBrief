"""Create Phase 3 Job Scout tables (`job_watches`, `job_postings`, `job_sync_runs`)."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261207_0007"
down_revision: str | Sequence[str] | None = "20261207_0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "job_watches",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column(
            "keywords",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("location", sa.Text(), nullable=True),
        sa.Column(
            "country",
            sa.String(length=64),
            nullable=False,
            server_default="Vietnam",
        ),
        sa.Column(
            "include_remote",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "enabled_boards",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "ats_urls",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("results_per_board", sa.Integer(), nullable=False, server_default="25"),
        sa.Column("max_age_days", sa.Integer(), nullable=False, server_default="21"),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_scanned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_job_watches_owner_enabled", "job_watches", ["owner_id", "is_enabled"])

    op.create_table(
        "job_postings",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("primary_board", sa.String(length=32), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=True),
        sa.Column("apply_url", sa.Text(), nullable=False),
        sa.Column("canonical_url_hash", sa.String(length=64), nullable=False),
        sa.Column("dedup_fingerprint", sa.String(length=64), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("company", sa.Text(), nullable=False),
        sa.Column("company_normalized", sa.Text(), nullable=False),
        sa.Column("location_raw", sa.Text(), nullable=True),
        sa.Column("country", sa.String(length=64), nullable=True),
        sa.Column("city", sa.String(length=128), nullable=True),
        sa.Column(
            "role_category",
            sa.String(length=32),
            nullable=False,
            server_default="other",
        ),
        sa.Column(
            "work_mode",
            sa.String(length=16),
            nullable=False,
            server_default="unknown",
        ),
        sa.Column(
            "seniority",
            sa.String(length=16),
            nullable=False,
            server_default="unknown",
        ),
        sa.Column(
            "employment_type",
            sa.String(length=16),
            nullable=False,
            server_default="unknown",
        ),
        sa.Column("salary_min", sa.Integer(), nullable=True),
        sa.Column("salary_max", sa.Integer(), nullable=True),
        sa.Column("salary_currency", sa.String(length=8), nullable=True),
        sa.Column("salary_interval", sa.String(length=16), nullable=True),
        sa.Column("salary_raw", sa.Text(), nullable=True),
        sa.Column(
            "source_tags",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "labels",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "skills",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("description_clean", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "seen_sources",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "raw_metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="new"),
        sa.Column("is_expired", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "owner_id",
            "canonical_url_hash",
            name="uq_job_postings_owner_canonical_url_hash",
        ),
        sa.CheckConstraint(
            "status IN ('new', 'saved', 'applied', 'ignored')",
            name="ck_job_postings_status",
        ),
        sa.CheckConstraint(
            "work_mode IN ('remote', 'hybrid', 'onsite', 'unknown')",
            name="ck_job_postings_work_mode",
        ),
        sa.CheckConstraint(
            "seniority IN ('intern', 'junior', 'mid', 'senior', 'staff_lead', 'unknown')",
            name="ck_job_postings_seniority",
        ),
        sa.CheckConstraint(
            "employment_type IN ('full_time', 'part_time', 'contract', 'internship', 'unknown')",
            name="ck_job_postings_employment_type",
        ),
    )
    op.create_index(
        "ix_job_postings_owner_feed",
        "job_postings",
        ["owner_id", "status", "is_expired", sa.text("posted_at DESC")],
    )
    op.create_index(
        "ix_job_postings_owner_dedup",
        "job_postings",
        ["owner_id", "dedup_fingerprint"],
    )
    op.create_index(
        "ix_job_postings_owner_facets",
        "job_postings",
        ["owner_id", "role_category", "work_mode"],
    )

    op.create_table(
        "job_sync_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("trigger_type", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("boards_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("boards_completed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("fetched_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("inserted_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("deduped_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("pruned_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "board_results_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "trigger_type IN ('manual', 'onboarding', 'scheduled')",
            name="ck_job_sync_runs_trigger_type",
        ),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'partial', 'failed')",
            name="ck_job_sync_runs_status",
        ),
    )
    op.create_index(
        "uq_job_sync_runs_owner_running",
        "job_sync_runs",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "ix_job_sync_runs_owner_started",
        "job_sync_runs",
        ["owner_id", sa.text("started_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_job_sync_runs_owner_started", table_name="job_sync_runs")
    op.drop_index("uq_job_sync_runs_owner_running", table_name="job_sync_runs")
    op.drop_table("job_sync_runs")

    op.drop_index("ix_job_postings_owner_facets", table_name="job_postings")
    op.drop_index("ix_job_postings_owner_dedup", table_name="job_postings")
    op.drop_index("ix_job_postings_owner_feed", table_name="job_postings")
    op.drop_table("job_postings")

    op.drop_index("ix_job_watches_owner_enabled", table_name="job_watches")
    op.drop_table("job_watches")
