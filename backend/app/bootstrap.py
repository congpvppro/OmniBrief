"""Composition root assembling process-scoped dependencies and FastAPI providers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import cast

import httpx
from fastapi import Request

from app.core.auth import OwnerAuthService
from app.core.config import EmbeddingSettings, LlmSettings, Settings
from app.infrastructure.database.session import DatabaseHealthChecker, DatabaseManager
from app.infrastructure.llm.client import OpenAICompatibleLlmClient
from app.modules.news.curation import NewsCurationWorkflow
from app.modules.news.embeddings import (
    NewsArticleEmbedder,
    OpenAICompatibleEmbeddingClient,
)
from app.modules.news.fetchers.github_trending import GithubTrendingSourceFetcher
from app.modules.news.fetchers.hacker_news import HackerNewsSourceFetcher
from app.modules.news.fetchers.hf_papers import HfPapersSourceFetcher
from app.modules.news.fetchers.rss import RssSourceFetcher
from app.modules.news.ports import (
    ArticleCurator,
    ArticleEmbedder,
    NewsRepository,
    SourceFetcher,
    SourceUrlValidator,
)
from app.modules.news.repository import SqlNewsRepository
from app.modules.news.service import NewsService, OutboundSourceUrlValidator
from app.workers.news_scheduler import NewsSyncScheduler


@dataclass(frozen=True)
class AppContainer:
    """Process-level wired dependencies stored on `app.state.container`."""

    settings: Settings
    owner_auth: OwnerAuthService
    db_health: DatabaseHealthChecker
    news_service: NewsService
    news_scheduler: NewsSyncScheduler | None = None
    db_manager: DatabaseManager | None = None
    http_client: httpx.AsyncClient | None = None


def build_container(
    *,
    settings: Settings,
    llm_settings: LlmSettings | None = None,
    embedding_settings: EmbeddingSettings | None = None,
    db_health: DatabaseHealthChecker | None = None,
    news_repository: NewsRepository | None = None,
    news_fetchers: Mapping[str, SourceFetcher] | None = None,
    news_curator: ArticleCurator | None = None,
    news_embedder: ArticleEmbedder | None = None,
    source_url_validator: SourceUrlValidator | None = None,
    news_scheduler: NewsSyncScheduler | None = None,
) -> AppContainer:
    """Instantiate infrastructure adapters unless overridden for tests."""
    owner_auth = OwnerAuthService(settings)
    resolved_llm = llm_settings if llm_settings is not None else LlmSettings()
    resolved_embedding = (
        embedding_settings if embedding_settings is not None else EmbeddingSettings()
    )

    db_manager: DatabaseManager | None = None
    if db_health is None or news_repository is None:
        db_manager = DatabaseManager(
            database_url=settings.database_url.get_secret_value(),
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            health_timeout_seconds=settings.database_health_timeout_seconds,
        )

    resolved_health = (
        db_health if db_health is not None else cast(DatabaseHealthChecker, db_manager)
    )
    if news_repository is not None:
        resolved_repo: NewsRepository = news_repository
    else:
        assert db_manager is not None
        resolved_repo = SqlNewsRepository(db_manager.session_factory)

    http_client: httpx.AsyncClient | None = None
    if (
        news_fetchers is None
        or news_curator is None
        or news_embedder is None
        or source_url_validator is None
    ):
        http_client = httpx.AsyncClient(follow_redirects=False)

    resolved_fetchers: Mapping[str, SourceFetcher]
    if news_fetchers is not None:
        resolved_fetchers = news_fetchers
    else:
        assert http_client is not None
        resolved_fetchers = {
            "rss": RssSourceFetcher(
                http_client=http_client,
                timeout_seconds=settings.news_fetch_timeout_seconds,
            ),
            "hf_papers": HfPapersSourceFetcher(
                http_client=http_client,
                timeout_seconds=settings.news_fetch_timeout_seconds,
                min_upvotes=settings.news_hf_min_upvotes,
            ),
            "hacker_news": HackerNewsSourceFetcher(
                http_client=http_client,
                timeout_seconds=settings.news_fetch_timeout_seconds,
                min_points=settings.news_hn_min_points,
                min_comments=settings.news_hn_min_comments,
            ),
            "github_trending": GithubTrendingSourceFetcher(
                http_client=http_client,
                timeout_seconds=settings.news_fetch_timeout_seconds,
                min_stars=settings.news_github_min_stars,
            ),
        }

    resolved_curator: ArticleCurator
    if news_curator is not None:
        resolved_curator = news_curator
    else:
        assert http_client is not None
        llm_client = OpenAICompatibleLlmClient(
            settings=resolved_llm,
            http_client=http_client,
        )
        resolved_curator = NewsCurationWorkflow(
            llm_client=llm_client,
            long_summary_min_score=resolved_llm.long_summary_min_score,
        )

    resolved_embedder: ArticleEmbedder
    if news_embedder is not None:
        resolved_embedder = news_embedder
    else:
        assert http_client is not None
        embedding_client = OpenAICompatibleEmbeddingClient(
            settings=resolved_embedding,
            http_client=http_client,
        )
        resolved_embedder = NewsArticleEmbedder(client=embedding_client)

    resolved_validator: SourceUrlValidator
    if source_url_validator is not None:
        resolved_validator = source_url_validator
    else:
        resolved_validator = OutboundSourceUrlValidator(
            http_client=http_client,
            timeout_seconds=settings.news_fetch_timeout_seconds,
        )

    news_service = NewsService(
        repository=resolved_repo,
        fetchers=resolved_fetchers,
        curator=resolved_curator,
        settings=settings,
        llm_settings=resolved_llm,
        embedder=resolved_embedder,
        embedding_settings=resolved_embedding,
        source_url_validator=resolved_validator,
    )

    resolved_scheduler: NewsSyncScheduler | None = None
    if settings.news_scheduler_enabled:
        resolved_scheduler = (
            news_scheduler
            if news_scheduler is not None
            else NewsSyncScheduler(
                news_service=news_service,
                owner_id=settings.owner_id,
                owner_email=settings.owner_email,
                interval_seconds=float(settings.news_sync_interval_minutes) * 60.0,
                run_timeout_seconds=settings.news_sync_timeout_seconds + 15.0,
            )
        )

    return AppContainer(
        settings=settings,
        owner_auth=owner_auth,
        db_health=resolved_health,
        news_service=news_service,
        news_scheduler=resolved_scheduler,
        db_manager=db_manager,
        http_client=http_client,
    )


def get_settings(request: Request) -> Settings:
    """Resolve typed application settings from the process container."""
    return cast(AppContainer, request.app.state.container).settings


def get_owner_auth_service(request: Request) -> OwnerAuthService:
    """Resolve OwnerAuthService from the process container."""
    return cast(AppContainer, request.app.state.container).owner_auth


def get_db_health_checker(request: Request) -> DatabaseHealthChecker:
    """Resolve DatabaseHealthChecker from the process container."""
    return cast(AppContainer, request.app.state.container).db_health


def get_news_service(request: Request) -> NewsService:
    """Resolve NewsService from the process container."""
    return cast(AppContainer, request.app.state.container).news_service
