"""Add encrypted scraper_credentials table and seed Phase 1.5 YouTube, Reddit, and X KOL sources."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261205_0005"
down_revision: str | Sequence[str] | None = "20261203_0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PHASE15_SEEDS: tuple[tuple[str, str, str, str, bool], ...] = (
    (
        "Andrej Karpathy",
        "youtube",
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCXUPKJO5MZQN11PqgIvyuvQ",
        "AI Video",
        True,
    ),
    (
        "Two Minute Papers",
        "youtube",
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCbfYPyITQ-7l4upoX8nvctg",
        "AI Video",
        True,
    ),
    (
        "Yannic Kilcher",
        "youtube",
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCZHmQk67mSJgfCCTn7xBfew",
        "AI Video",
        True,
    ),
    (
        "r/MachineLearning",
        "reddit",
        "https://www.reddit.com/r/MachineLearning/hot.json",
        "Reddit Discussions",
        True,
    ),
    (
        "r/LocalLLaMA",
        "reddit",
        "https://www.reddit.com/r/LocalLLaMA/hot.json",
        "Reddit Discussions",
        True,
    ),
    (
        "Andrej Karpathy (X)",
        "x_kol",
        "https://x.com/karpathy",
        "X KOL",
        False,
    ),
    (
        "OpenAI (X)",
        "x_kol",
        "https://x.com/OpenAI",
        "X KOL",
        False,
    ),
    (
        "Anthropic (X)",
        "x_kol",
        "https://x.com/AnthropicAI",
        "X KOL",
        False,
    ),
)


def upgrade() -> None:
    op.create_table(
        "scraper_credentials",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("encrypted_payload", sa.Text(), nullable=False),
        sa.Column("cookie_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="connected"),
        sa.Column("status_detail", sa.Text(), nullable=True),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "owner_id",
            "provider",
            name="uq_scraper_credentials_owner_provider",
        ),
    )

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
            "is_enabled": is_enabled,
            "config_json": {},
            "last_fetched_at": None,
            "created_at": now,
            "updated_at": now,
        }
        for name, source_type, url, category, is_enabled in _PHASE15_SEEDS
    ]
    stmt = (
        postgresql.insert(sources_table).values(rows).on_conflict_do_nothing(index_elements=["url"])
    )
    op.execute(stmt)


def downgrade() -> None:
    sources_table = sa.table("sources", sa.column("url", sa.Text()))
    urls = [url for _, _, url, _, _ in _PHASE15_SEEDS]
    op.execute(sa.delete(sources_table).where(sources_table.c.url.in_(urls)))
    op.drop_table("scraper_credentials")
