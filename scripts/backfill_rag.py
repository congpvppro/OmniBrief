"""Batch CLI backfill & pruning for Phase 4 LlamaIndex RAG (`rag_chunks`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
if str(_REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "backend"))

from agent.config import AgentSettings  # noqa: E402
from agent.contracts.rag import CorpusDomain, SourceDocument  # noqa: E402
from agent.models.embedding import OpenAICompatibleEmbeddingAdapter  # noqa: E402
from agent.rag.index import PostgresPgVectorChunkStore, RagIndexer  # noqa: E402
from agent.rag.ingestion import (  # noqa: E402
    build_email_document,
    build_job_document,
    build_master_cv_document,
    build_news_document,
)

from app.core.config import Settings, normalize_asyncpg_database_url  # noqa: E402

BackfillDomain = Literal["news", "jobs", "email", "cv", "all"]


def _is_cloud_url(base_url: str) -> bool:
    host = (urlparse(base_url.strip()).hostname or "").lower()
    return host not in {"localhost", "127.0.0.1", "::1"}


_FETCH_NEWS_SQL = sa.text(
    """
    SELECT id, title, canonical_url, summary, raw_content, source_name,
           source_type, tags, published_at
    FROM news_articles
    ORDER BY published_at DESC
    """
)

_FETCH_JOBS_SQL = sa.text(
    """
    SELECT id, title, company, apply_url, description_clean, work_mode,
           role_category, seniority, status, is_expired, skills, posted_at
    FROM job_postings
    WHERE owner_id = :owner_id
    ORDER BY posted_at DESC NULLS LAST
    """
)

_FETCH_EMAILS_SQL = sa.text(
    """
    SELECT
        e.id,
        e.thread_id,
        e.from_name,
        e.from_email,
        e.subject,
        e.body_clean,
        e.received_at,
        COALESCE(
            (
                SELECT f.value
                FROM email_feedback f
                WHERE f.email_id = e.id AND f.kind = 'corrected_tray'
                ORDER BY f.created_at DESC
                LIMIT 1
            ),
            c.tray
        ) AS effective_tray,
        c.topic
    FROM emails e
    LEFT JOIN email_classifications c ON c.email_id = e.id
    WHERE e.owner_id = :owner_id
    ORDER BY e.received_at DESC
    """
)

_FETCH_CV_SQL = sa.text(
    """
    SELECT id, title, content_markdown, source_format, source_filename, updated_at
    FROM master_cvs
    WHERE owner_id = :owner_id
    """
)


async def _load_domain_documents(
    *,
    engine: AsyncEngine,
    owner_id: UUID,
    domain: Literal["news", "jobs", "email", "cv"],
) -> list[SourceDocument]:
    docs: list[SourceDocument] = []
    async with engine.connect() as conn:
        if domain == "news":
            rows = (await conn.execute(_FETCH_NEWS_SQL)).mappings().all()
            for row in rows:
                docs.append(
                    build_news_document(
                        owner_id=owner_id,
                        article_id=row["id"],
                        title=row["title"],
                        canonical_url=row["canonical_url"],
                        summary=row["summary"],
                        raw_content=row["raw_content"],
                        source_name=row["source_name"],
                        source_type=row["source_type"],
                        tags=tuple(row["tags"] or ()),
                        published_at=row["published_at"],
                    )
                )
        elif domain == "jobs":
            rows = (await conn.execute(_FETCH_JOBS_SQL, {"owner_id": owner_id})).mappings().all()
            for row in rows:
                docs.append(
                    build_job_document(
                        owner_id=owner_id,
                        posting_id=row["id"],
                        title=row["title"],
                        company=row["company"],
                        apply_url=row["apply_url"],
                        description_clean=row["description_clean"],
                        work_mode=row["work_mode"],
                        role_category=row["role_category"],
                        seniority=row["seniority"],
                        status=row["status"],
                        is_expired=bool(row["is_expired"]),
                        skills=tuple(row["skills"] or ()),
                        posted_at=row["posted_at"],
                    )
                )
        elif domain == "email":
            rows = (await conn.execute(_FETCH_EMAILS_SQL, {"owner_id": owner_id})).mappings().all()
            for row in rows:
                doc = build_email_document(
                    owner_id=owner_id,
                    email_id=row["id"],
                    thread_id=row["thread_id"],
                    from_name=row["from_name"],
                    from_email=row["from_email"],
                    subject=row["subject"],
                    body_clean=row["body_clean"],
                    tray=row["effective_tray"],
                    topic=row["topic"],
                    received_at=row["received_at"],
                )
                if doc is not None:
                    docs.append(doc)
        elif domain == "cv":
            rows = (await conn.execute(_FETCH_CV_SQL, {"owner_id": owner_id})).mappings().all()
            for row in rows:
                docs.append(
                    build_master_cv_document(
                        owner_id=owner_id,
                        master_cv_id=row["id"],
                        title=row["title"],
                        content_markdown=row["content_markdown"],
                        source_format=row["source_format"],
                        source_filename=row["source_filename"],
                        updated_at=row["updated_at"],
                    )
                )
    return docs


async def run_backfill(
    *,
    domain: BackfillDomain,
    owner_id: UUID | None = None,
    batch_size: int = 25,
    dry_run: bool = False,
) -> dict[str, dict[str, int]]:
    """Backfill and prune RAG chunks across selected OmniBrief corpora."""
    app_settings = Settings()
    agent_settings = AgentSettings()
    target_owner = owner_id or app_settings.owner_id

    async_url = normalize_asyncpg_database_url(app_settings.database_url.get_secret_value())
    engine = create_async_engine(async_url, pool_pre_ping=True)
    try:
        store = PostgresPgVectorChunkStore(engine=engine)
        embedder = OpenAICompatibleEmbeddingAdapter(settings=agent_settings)
        indexer = RagIndexer(
            chunk_store=store,
            embedding_port=embedder,
            chunk_size=agent_settings.chunk_size,
            chunk_overlap=agent_settings.chunk_overlap,
        )

        selected: tuple[Literal["news", "jobs", "email", "cv"], ...] = (
            ("news", "jobs", "email", "cv") if domain == "all" else (domain,)
        )
        report: dict[str, dict[str, int]] = {}
        for dom in selected:
            docs = await _load_domain_documents(engine=engine, owner_id=target_owner, domain=dom)
            counts: dict[str, int] = {
                "candidates": len(docs),
                "indexed": 0,
                "skipped_unchanged": 0,
                "degraded_keyword_only": 0,
                "pruned": 0,
            }
            if dry_run:
                report[dom] = counts
                continue

            if (
                dom == "email"
                and _is_cloud_url(agent_settings.embedding_base_url)
                and not agent_settings.allow_cloud_for_email
            ):
                print(
                    "Skipping email RAG backfill: cloud embedding blocked while "
                    "AGENT_ALLOW_CLOUD_FOR_EMAIL=false.",
                    file=sys.stderr,
                )
                counts["skipped_privacy_policy"] = len(docs)
                report[dom] = counts
                continue

            if (
                dom == "cv"
                and _is_cloud_url(agent_settings.embedding_base_url)
                and not agent_settings.allow_cloud_for_cv
            ):
                print(
                    "Skipping cv RAG backfill: cloud embedding blocked while "
                    "AGENT_ALLOW_CLOUD_FOR_CV=false.",
                    file=sys.stderr,
                )
                counts["skipped_privacy_policy"] = len(docs)
                report[dom] = counts
                continue

            for start in range(0, len(docs), max(1, batch_size)):
                batch: Sequence[SourceDocument] = docs[start : start + max(1, batch_size)]
                for doc in batch:
                    res = await indexer.upsert_document(doc)
                    if res.status in counts:
                        counts[res.status] += 1

            active_ids = {doc.source_id for doc in docs}
            domain_typed: CorpusDomain = dom
            counts["pruned"] = await indexer.prune_missing_sources(
                owner_id=target_owner,
                domain=domain_typed,
                active_source_ids=active_ids,
            )
            report[dom] = counts
        return report
    finally:
        await engine.dispose()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Backfill OmniBrief Phase 4 LlamaIndex RAG store.")
    parser.add_argument(
        "--domain",
        choices=("news", "jobs", "email", "cv", "all"),
        default="all",
        help="Corpus domain to backfill.",
    )
    parser.add_argument("--owner-id", type=UUID, default=None, help="Override Owner UUID.")
    parser.add_argument("--batch-size", type=int, default=25, help="Documents per batch.")
    parser.add_argument("--dry-run", action="store_true", help="Count candidate documents only.")
    return parser


def main() -> int:
    args = _build_parser().parse_args()
    summary = asyncio.run(
        run_backfill(
            domain=args.domain,
            owner_id=args.owner_id,
            batch_size=args.batch_size,
            dry_run=bool(args.dry_run),
        )
    )
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
