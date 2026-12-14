"""Create Phase 4 `rag_chunks` table with pgvector HNSW cosine index."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "20261214_0008"
down_revision: str | Sequence[str] | None = "20261207_0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rag_chunks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("domain", sa.String(length=16), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("locator", sa.String(length=64), nullable=False),
        sa.Column("chunk_text", sa.Text(), nullable=False),
        sa.Column("source_title", sa.Text(), nullable=False, server_default=""),
        sa.Column("canonical_url", sa.Text(), nullable=True),
        sa.Column("embedding_version", sa.String(length=128), nullable=False),
        sa.Column("embedding", Vector(768), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("indexed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "domain IN ('news', 'jobs', 'email', 'cv')",
            name="ck_rag_chunks_domain",
        ),
        sa.UniqueConstraint(
            "owner_id",
            "domain",
            "source_id",
            "chunk_index",
            name="uq_rag_chunks_owner_domain_source_idx",
        ),
    )
    op.create_index(
        "ix_rag_chunks_owner_domain_source",
        "rag_chunks",
        ["owner_id", "domain", "source_id"],
    )
    op.create_index(
        "ix_rag_chunks_owner_domain_published",
        "rag_chunks",
        ["owner_id", "domain", sa.desc("published_at")],
    )
    op.create_index(
        "ix_rag_chunks_metadata_gin",
        "rag_chunks",
        ["metadata_json"],
        postgresql_using="gin",
    )
    op.create_index(
        "ix_rag_chunks_embedding_hnsw",
        "rag_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_rag_chunks_embedding_hnsw", table_name="rag_chunks")
    op.drop_index("ix_rag_chunks_metadata_gin", table_name="rag_chunks")
    op.drop_index("ix_rag_chunks_owner_domain_published", table_name="rag_chunks")
    op.drop_index("ix_rag_chunks_owner_domain_source", table_name="rag_chunks")
    op.drop_table("rag_chunks")
