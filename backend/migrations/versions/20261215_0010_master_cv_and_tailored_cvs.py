"""Create Phase 4 `master_cvs` and `tailored_cvs` tables."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261215_0010"
down_revision: str | Sequence[str] | None = "20261214_0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "master_cvs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.Text(), nullable=False, server_default="Master CV"),
        sa.Column("content_markdown", sa.Text(), nullable=False),
        sa.Column("source_format", sa.String(length=16), nullable=False),
        sa.Column("source_filename", sa.Text(), nullable=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("owner_id", name="uq_master_cvs_owner_id"),
        sa.CheckConstraint(
            "source_format IN ('markdown', 'text', 'pdf')",
            name="ck_master_cvs_source_format",
        ),
    )

    op.create_table(
        "tailored_cvs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "job_posting_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("job_postings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "master_cv_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("master_cvs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("master_cv_hash", sa.String(length=64), nullable=False),
        sa.Column("job_title", sa.Text(), nullable=False),
        sa.Column("company", sa.Text(), nullable=False),
        sa.Column("tailored_markdown", sa.Text(), nullable=False),
        sa.Column(
            "diffs_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "match_summary_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "confirmed_facts_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_tailored_cvs_owner_job_updated",
        "tailored_cvs",
        ["owner_id", "job_posting_id", sa.desc("updated_at")],
    )
    op.create_index(
        "ix_tailored_cvs_owner_updated",
        "tailored_cvs",
        ["owner_id", sa.desc("updated_at")],
    )


def downgrade() -> None:
    op.drop_index("ix_tailored_cvs_owner_updated", table_name="tailored_cvs")
    op.drop_index("ix_tailored_cvs_owner_job_updated", table_name="tailored_cvs")
    op.drop_table("tailored_cvs")
    op.drop_table("master_cvs")
