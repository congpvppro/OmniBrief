"""FastAPI application factory and lifespan management."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from agent.memory.checkpoint import open_postgres_checkpointer
from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import SQLAlchemyError

from app.bootstrap import build_container
from app.core.config import (
    EmailSettings,
    EmbeddingSettings,
    GmailOAuthSettings,
    JevSettings,
    LlmSettings,
    Settings,
)
from app.core.errors import (
    DatabaseUnavailableError,
    TraceIdMiddleware,
    register_exception_handlers,
)
from app.core.logging import configure_logging, log_event
from app.infrastructure.browser.playwright_runner import BrowserPageFetcher
from app.infrastructure.browser.x_interactive_login import XInteractiveLoginPort
from app.infrastructure.database.session import DatabaseHealthChecker
from app.modules.auth.router import router as auth_router
from app.modules.chat.ports import ChatAgentRunner, ChatRepository
from app.modules.chat.router import router as chat_router
from app.modules.cv.ports import CvRagIndexerPort, CvRepository
from app.modules.cv.router import router as cv_router
from app.modules.email.ports import (
    EmailClassifier,
    EmailRepository,
    GmailClient,
    GmailOAuthClient,
)
from app.modules.email.router import router as email_router
from app.modules.health.router import router as health_router
from app.modules.jobs.ports import JobEnricher, JobSourceAdapter, JobsRepository
from app.modules.jobs.router import router as jobs_router
from app.modules.jobs.service import UrlValidator
from app.modules.news.ports import (
    ArticleCurator,
    ArticleEmbedder,
    NewsRepository,
    SourceFetcher,
    SourceUrlValidator,
)
from app.modules.news.router import router as news_router
from app.workers.email_scheduler import EmailSyncScheduler
from app.workers.jobs_scheduler import JobsSyncScheduler
from app.workers.news_scheduler import NewsSyncScheduler

logger = logging.getLogger("omnibrief.main")


def create_app(
    *,
    settings: Settings | None = None,
    llm_settings: LlmSettings | None = None,
    embedding_settings: EmbeddingSettings | None = None,
    gmail_oauth_settings: GmailOAuthSettings | None = None,
    jev_settings: JevSettings | None = None,
    email_settings: EmailSettings | None = None,
    db_health: DatabaseHealthChecker | None = None,
    news_repository: NewsRepository | None = None,
    news_fetchers: Mapping[str, SourceFetcher] | None = None,
    news_curator: ArticleCurator | None = None,
    news_embedder: ArticleEmbedder | None = None,
    source_url_validator: SourceUrlValidator | None = None,
    news_scheduler: NewsSyncScheduler | None = None,
    browser_fetcher: BrowserPageFetcher | None = None,
    interactive_x_login: XInteractiveLoginPort | None = None,
    email_repository: EmailRepository | None = None,
    gmail_oauth_client: GmailOAuthClient | None = None,
    gmail_client: GmailClient | None = None,
    email_classifier: EmailClassifier | None = None,
    email_scheduler: EmailSyncScheduler | None = None,
    job_repository: JobsRepository | None = None,
    job_adapters: Mapping[str, JobSourceAdapter] | None = None,
    job_enricher: JobEnricher | None = None,
    job_url_validator: UrlValidator | None = None,
    jobs_scheduler: JobsSyncScheduler | None = None,
    chat_repository: ChatRepository | None = None,
    chat_agent_runner: ChatAgentRunner | None = None,
    chat_checkpointer: Any = None,
    cv_repository: CvRepository | None = None,
    cv_rag_indexer: CvRagIndexerPort | None = None,
) -> FastAPI:
    """Create and configure the OmniBrief FastAPI application."""
    configure_logging()
    resolved_settings = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as exit_stack:
            resolved_checkpointer = chat_checkpointer
            uses_real_postgres = (
                db_health is None
                or news_repository is None
                or email_repository is None
                or job_repository is None
            )
            if resolved_checkpointer is None and chat_agent_runner is None and uses_real_postgres:
                try:
                    resolved_checkpointer = await exit_stack.enter_async_context(
                        open_postgres_checkpointer(
                            resolved_settings.database_url.get_secret_value()
                        )
                    )
                except (DatabaseUnavailableError, SQLAlchemyError, OSError, Exception) as exc:
                    log_event(
                        logger,
                        logging.WARNING,
                        "chat_postgres_checkpointer_deferred",
                        error_type=type(exc).__name__,
                    )
                    resolved_checkpointer = None

            container = build_container(
                settings=resolved_settings,
                llm_settings=llm_settings,
                embedding_settings=embedding_settings,
                gmail_oauth_settings=gmail_oauth_settings,
                jev_settings=jev_settings,
                email_settings=email_settings,
                db_health=db_health,
                news_repository=news_repository,
                news_fetchers=news_fetchers,
                news_curator=news_curator,
                news_embedder=news_embedder,
                source_url_validator=source_url_validator,
                news_scheduler=news_scheduler,
                browser_fetcher=browser_fetcher,
                interactive_x_login=interactive_x_login,
                email_repository=email_repository,
                gmail_oauth_client=gmail_oauth_client,
                gmail_client=gmail_client,
                email_classifier=email_classifier,
                email_scheduler=email_scheduler,
                job_repository=job_repository,
                job_adapters=job_adapters,
                job_enricher=job_enricher,
                job_url_validator=job_url_validator,
                jobs_scheduler=jobs_scheduler,
                chat_repository=chat_repository,
                chat_agent_runner=chat_agent_runner,
                chat_checkpointer=resolved_checkpointer,
                cv_repository=cv_repository,
                cv_rag_indexer=cv_rag_indexer,
            )
            app.state.container = container
            if container.db_manager is not None and news_repository is None:
                try:
                    inserted = await container.news_service.seed_default_sources()
                    if inserted > 0:
                        log_event(
                            logger,
                            logging.INFO,
                            "news_default_sources_seeded",
                            inserted_count=inserted,
                        )
                except (DatabaseUnavailableError, SQLAlchemyError, OSError) as exc:
                    log_event(
                        logger,
                        logging.WARNING,
                        "news_startup_seed_deferred",
                        error_type=type(exc).__name__,
                    )
            if container.news_scheduler is not None:
                container.news_scheduler.start()
            if container.email_scheduler is not None:
                container.email_scheduler.start()
            if container.jobs_scheduler is not None:
                container.jobs_scheduler.start()
            try:
                yield
            finally:
                if container.news_scheduler is not None:
                    await container.news_scheduler.stop()
                if container.email_scheduler is not None:
                    await container.email_scheduler.stop()
                if container.jobs_scheduler is not None:
                    await container.jobs_scheduler.stop()
                await container.email_service.shutdown()
                await container.jobs_service.shutdown()
                await container.news_service.shutdown()
                if container.browser_runner is not None:
                    await container.browser_runner.aclose()
                if container.http_client is not None:
                    await container.http_client.aclose()
                if container.db_manager is not None:
                    await container.db_manager.dispose()

    app = FastAPI(
        title="OmniBrief API",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.add_middleware(TraceIdMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.parsed_cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Trace-Id"],
    )
    register_exception_handlers(app)

    api_v1 = APIRouter(prefix="/api/v1")
    api_v1.include_router(health_router)
    api_v1.include_router(auth_router)
    api_v1.include_router(news_router)
    api_v1.include_router(email_router)
    api_v1.include_router(jobs_router)
    api_v1.include_router(chat_router)
    api_v1.include_router(cv_router)
    app.include_router(api_v1)
    return app
