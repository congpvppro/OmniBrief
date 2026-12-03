"""Add 768-dim pgvector embedding column and HNSW cosine index to news_articles."""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "20261203_0003"
down_revision: str | Sequence[str] | None = "20261203_0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "news_articles",
        sa.Column("embedding", Vector(768), nullable=True),
    )
    op.create_index(
        "ix_news_articles_embedding_hnsw",
        "news_articles",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_with={"m": 16, "ef_construction": 64},
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    op.drop_index("ix_news_articles_embedding_hnsw", table_name="news_articles")
    op.drop_column("news_articles", "embedding")
