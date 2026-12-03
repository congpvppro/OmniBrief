"""Seed Hugging Face Daily Papers, Hacker News, and GitHub Trending default sources."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261203_0004"
down_revision: str | Sequence[str] | None = "20261203_0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_MULTI_SOURCE_SEEDS: tuple[tuple[str, str, str, str], ...] = (
    (
        "Hugging Face Daily Papers",
        "hf_papers",
        "https://huggingface.co/api/daily_papers",
        "AI Research",
    ),
    (
        "Hacker News",
        "hacker_news",
        "https://hacker-news.firebaseio.com/v0/topstories.json",
        "Community",
    ),
    (
        "GitHub Trending",
        "github_trending",
        "https://github.com/trending?since=daily",
        "Open Source",
    ),
)


def upgrade() -> None:
    sources_table = sa.table(
        "sources",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("name", sa.String(length=200)),
        sa.column("source_type", sa.String(length=32)),
        sa.column("url", sa.Text()),
        sa.column("category", sa.String(length=64)),
        sa.column("is_enabled", sa.Boolean()),
        sa.column("config_json", postgresql.JSONB(astext_type=sa.Text())),
        sa.column("last_fetched_at", sa.DateTime(timezone=True)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    now = datetime.now(UTC)
    rows = [
        {
            "id": uuid4(),
            "name": name,
            "source_type": source_type,
            "url": url,
            "category": category,
            "is_enabled": True,
            "config_json": {},
            "last_fetched_at": None,
            "created_at": now,
            "updated_at": now,
        }
        for name, source_type, url, category in _MULTI_SOURCE_SEEDS
    ]
    stmt = (
        postgresql.insert(sources_table).values(rows).on_conflict_do_nothing(index_elements=["url"])
    )
    op.execute(stmt)


def downgrade() -> None:
    sources_table = sa.table("sources", sa.column("url", sa.Text()))
    urls = [url for _, _, url, _ in _MULTI_SOURCE_SEEDS]
    op.execute(sa.delete(sources_table).where(sources_table.c.url.in_(urls)))
