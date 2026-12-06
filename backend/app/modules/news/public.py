"""Stable cross-feature public facade and DTOs exposed by the `news` module."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.core.actor import ActorContext
from app.modules.news.errors import ArticleNotFoundError
from app.modules.news.ports import ArticleRecord
from app.modules.news.service import NewsService


@dataclass(frozen=True)
class NewsArticleSummary:
    """Public summary DTO safe for cross-module readers and AI tools."""

    id: UUID
    title: str
    source_name: str
    source_type: str
    summary: str
    canonical_url: str
    tags: tuple[str, ...]
    importance_score: int
    signal_heat_count: int
    published_at: datetime
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class NewsArticleDetail:
    """Public detail DTO containing sanitized body text and provenance."""

    id: UUID
    title: str
    source_name: str
    source_type: str
    canonical_url: str
    summary: str
    long_summary: str | None
    raw_content: str
    tags: tuple[str, ...]
    importance_score: int
    signal_heat_count: int
    published_at: datetime
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class TrendingRepoSummary:
    """Public DTO representing a curated GitHub Trending repository Article."""

    id: UUID
    title: str
    canonical_url: str
    summary: str
    tags: tuple[str, ...]
    importance_score: int
    published_at: datetime
    repo_full_name: str | None = None
    language: str | None = None
    stars: int | None = None
    stars_today: int | None = None
    forks: int | None = None


class NewsFacade(Protocol):
    """Cross-module protocol enforcing ActorContext at all callers (`ARC-04`, `ARC-08`)."""

    async def search_news(
        self, *, actor: ActorContext, query: str, limit: int = 10
    ) -> list[NewsArticleSummary]: ...

    async def get_article_detail(
        self, *, actor: ActorContext, article_id: UUID
    ) -> NewsArticleDetail | None: ...

    async def list_trending_repos(
        self, *, actor: ActorContext, limit: int = 10
    ) -> list[TrendingRepoSummary]: ...


def _opt_str(value: object) -> str | None:
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned if cleaned else None
    return None


def _opt_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _to_summary_dto(article: ArticleRecord) -> NewsArticleSummary:
    return NewsArticleSummary(
        id=article.id,
        title=article.title,
        source_name=article.source_name,
        source_type=article.source_type,
        summary=article.summary,
        canonical_url=article.canonical_url,
        tags=article.tags,
        importance_score=article.importance_score,
        signal_heat_count=article.signal_heat_count,
        published_at=article.published_at,
        metadata=dict(article.metadata_json),
    )


class NewsPublicFacade:
    """Stable adapter delegating cross-feature read operations to `NewsService`."""

    def __init__(self, service: NewsService) -> None:
        self._service = service

    async def search_news(
        self, *, actor: ActorContext, query: str, limit: int = 10
    ) -> list[NewsArticleSummary]:
        records = await self._service.search_articles(actor=actor, query=query, limit=limit)
        return [_to_summary_dto(item) for item in records]

    async def get_article_detail(
        self, *, actor: ActorContext, article_id: UUID
    ) -> NewsArticleDetail | None:
        try:
            article = await self._service.get_article_detail(actor=actor, article_id=article_id)
        except ArticleNotFoundError:
            return None
        return NewsArticleDetail(
            id=article.id,
            title=article.title,
            source_name=article.source_name,
            source_type=article.source_type,
            canonical_url=article.canonical_url,
            summary=article.summary,
            long_summary=article.long_summary,
            raw_content=article.raw_content,
            tags=article.tags,
            importance_score=article.importance_score,
            signal_heat_count=article.signal_heat_count,
            published_at=article.published_at,
            metadata=dict(article.metadata_json),
        )

    async def list_trending_repos(
        self, *, actor: ActorContext, limit: int = 10
    ) -> list[TrendingRepoSummary]:
        records = await self._service.list_trending_repos(actor=actor, limit=limit)
        return [
            TrendingRepoSummary(
                id=item.id,
                title=item.title,
                canonical_url=item.canonical_url,
                summary=item.summary,
                tags=item.tags,
                importance_score=item.importance_score,
                published_at=item.published_at,
                repo_full_name=_opt_str(item.metadata_json.get("repo_full_name")) or item.title,
                language=_opt_str(item.metadata_json.get("language")),
                stars=_opt_int(item.metadata_json.get("stars")),
                stars_today=_opt_int(item.metadata_json.get("stars_today")),
                forks=_opt_int(item.metadata_json.get("forks")),
            )
            for item in records
        ]
