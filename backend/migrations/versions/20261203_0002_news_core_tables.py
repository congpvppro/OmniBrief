"""Create core news tables (sources, news_articles, ingestion_runs) and seed RSS feeds."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "20261203_0002"
down_revision: str | Sequence[str] | None = "20261203_0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SEED_AI_RSS_SOURCES: tuple[tuple[str, str, str], ...] = (
    ("OpenAI News", "https://openai.com/news/rss.xml", "AI Labs"),
    ("Anthropic News", "https://www.anthropic.com/news/rss.xml", "AI Labs"),
    ("Google DeepMind Blog", "https://deepmind.google/blog/rss.xml", "AI Labs"),
    ("Google Research Blog", "https://research.google/blog/rss", "AI Research"),
    ("Hugging Face Blog", "https://huggingface.co/blog/feed.xml", "AI Labs"),
    ("Meta Engineering AI", "https://engineering.fb.com/category/ml-applications/feed", "AI Labs"),
    (
        "NVIDIA Technical Blog AI",
        "https://developer.nvidia.com/blog/category/generative-ai/feed",
        "AI Labs",
    ),
    ("Microsoft Research Blog", "https://www.microsoft.com/en-us/research/feed", "AI Research"),
    ("BAIR Blog", "https://bair.berkeley.edu/blog/feed.xml", "AI Research"),
    ("Lil'Log", "https://lilianweng.github.io/index.xml", "Engineering Blogs"),
    ("Simon Willison's Weblog", "https://simonwillison.net/atom/everything", "Engineering Blogs"),
    ("Ahead of AI", "https://magazine.sebastianraschka.com/feed", "Engineering Blogs"),
    ("Latent Space", "https://www.latent.space/feed", "Engineering Blogs"),
    ("Import AI", "https://importai.substack.com/feed", "Newsletters"),
    (
        "MIT Technology Review AI",
        "https://www.technologyreview.com/topic/artificial-intelligence/feed",
        "AI Media",
    ),
    ("Ars Technica AI", "https://arstechnica.com/tag/artificial-intelligence/feed", "AI Media"),
)


def upgrade() -> None:
    sources_table = op.create_table(
        "sources",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("url", sa.Text(), nullable=False, unique=True),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "config_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("last_fetched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_sources_source_type", "sources", ["source_type"])

    op.create_table(
        "news_articles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "source_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sources.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("source_name", sa.String(length=200), nullable=False),
        sa.Column("canonical_url", sa.Text(), nullable=False, unique=True),
        sa.Column("url_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("simhash", sa.BigInteger(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("raw_content", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("long_summary", sa.Text(), nullable=True),
        sa.Column(
            "tags",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("importance_score", sa.SmallInteger(), nullable=False),
        sa.Column("signal_heat_count", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column(
            "related_sources_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "metadata_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "importance_score >= 1 AND importance_score <= 10", name="ck_news_score"
        ),
        sa.CheckConstraint("signal_heat_count >= 1", name="ck_news_signal_heat"),
    )
    op.create_index("ix_news_articles_source_type", "news_articles", ["source_type"])
    op.create_index(
        "ix_news_articles_brief_ranking",
        "news_articles",
        [sa.text("importance_score DESC"), sa.text("published_at DESC")],
    )
    op.create_index(
        "ix_news_articles_fetched_at",
        "news_articles",
        [sa.text("fetched_at DESC")],
    )

    op.create_table(
        "ingestion_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("trigger_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("fetched_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("deduplicated_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("curated_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("dropped_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("failed_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_ingestion_runs_started_at",
        "ingestion_runs",
        [sa.text("started_at DESC")],
    )

    now = datetime.now(UTC)
    seed_rows = [
        {
            "id": uuid4(),
            "name": name,
            "source_type": "rss",
            "url": url,
            "category": category,
            "is_enabled": True,
            "config_json": {},
            "last_fetched_at": None,
            "created_at": now,
            "updated_at": now,
        }
        for name, url, category in _SEED_AI_RSS_SOURCES
    ]
    insert_stmt = (
        postgresql.insert(sources_table)
        .values(seed_rows)
        .on_conflict_do_nothing(index_elements=["url"])
    )
    op.execute(insert_stmt)


def downgrade() -> None:
    op.drop_index("ix_ingestion_runs_started_at", table_name="ingestion_runs")
    op.drop_table("ingestion_runs")
    op.drop_index("ix_news_articles_fetched_at", table_name="news_articles")
    op.drop_index("ix_news_articles_brief_ranking", table_name="news_articles")
    op.drop_index("ix_news_articles_source_type", table_name="news_articles")
    op.drop_table("news_articles")
    op.drop_index("ix_sources_source_type", table_name="sources")
    op.drop_table("sources")
