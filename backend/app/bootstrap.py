"""Composition root assembling process-scoped dependencies and FastAPI providers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

import httpx
from fastapi import Request

from app.core.auth import OwnerAuthService
from app.core.config import (
    EmailSettings,
    EmbeddingSettings,
    GmailOAuthSettings,
    JevSettings,
    LlmSettings,
    Settings,
)
from app.core.crypto import SecretBox
from app.infrastructure.browser.playwright_runner import BrowserPageFetcher, PlaywrightBrowserRunner
from app.infrastructure.browser.x_interactive_login import (
    PlaywrightInteractiveXLogin,
    XInteractiveLoginPort,
)
from app.infrastructure.database.session import DatabaseHealthChecker, DatabaseManager
from app.infrastructure.llm.client import OpenAICompatibleLlmClient
from app.modules.chat.adapters import build_inprocess_chat_runner
from app.modules.chat.ports import ChatAgentRunner, ChatRepository
from app.modules.chat.repository import InMemoryFallbackChatRepository, SqlChatRepository
from app.modules.chat.service import ChatService
from app.modules.cv.ports import CvRagIndexerPort, CvRepository
from app.modules.cv.public import CvFacade, CvPublicFacade
from app.modules.cv.rag_indexer import RagMasterCvIndexer
from app.modules.cv.repository import InMemoryCvRepository, SqlCvRepository
from app.modules.cv.service import CvService
from app.modules.email.classifier import build_email_classifier
from app.modules.email.drainer import EmailTriageDrainer
from app.modules.email.gmail_client import HttpGmailClient
from app.modules.email.oauth import HttpGmailOAuthClient
from app.modules.email.ports import (
    EmailClassifier,
    EmailRepository,
    GmailClient,
    GmailOAuthClient,
)
from app.modules.email.public import EmailFacade, EmailPublicFacade
from app.modules.email.repository import SqlEmailRepository
from app.modules.email.service import EmailService, EmailSyncConfig
from app.modules.jobs.adapters.ats_adapter import AtsJobSourceAdapter
from app.modules.jobs.adapters.itviec import ItViecAdapter
from app.modules.jobs.adapters.jobspy_adapter import JobSpyAdapter
from app.modules.jobs.adapters.topdev import TopDevAdapter
from app.modules.jobs.adapters.vietnamworks import VietnamWorksAdapter
from app.modules.jobs.ports import JobEnricher, JobSourceAdapter, JobsRepository
from app.modules.jobs.public import JobsFacade, JobsPublicFacade
from app.modules.jobs.repository import SqlJobRepository
from app.modules.jobs.service import JobsService, JobsSyncConfig, UrlValidator
from app.modules.news.curation import NewsCurationWorkflow
from app.modules.news.embeddings import (
    NewsArticleEmbedder,
    OpenAICompatibleEmbeddingClient,
)
from app.modules.news.fetchers.github_trending import GithubTrendingSourceFetcher
from app.modules.news.fetchers.hacker_news import HackerNewsSourceFetcher
from app.modules.news.fetchers.hf_papers import HfPapersSourceFetcher
from app.modules.news.fetchers.reddit import RedditSourceFetcher
from app.modules.news.fetchers.rss import RssSourceFetcher
from app.modules.news.fetchers.x_kol import XKolSourceFetcher
from app.modules.news.fetchers.youtube import YoutubeSourceFetcher
from app.modules.news.ports import (
    ArticleCurator,
    ArticleEmbedder,
    NewsRepository,
    SourceFetcher,
    SourceUrlValidator,
)
from app.modules.news.public import NewsFacade, NewsPublicFacade
from app.modules.news.repository import SqlNewsRepository
from app.modules.news.service import (
    NewsService,
    OutboundSourceUrlValidator,
    OwnerScraperCredentialStore,
)
from app.workers.email_scheduler import EmailSyncScheduler
from app.workers.jobs_scheduler import JobsSyncScheduler
from app.workers.news_scheduler import NewsSyncScheduler


@dataclass(frozen=True)
class AppContainer:
    """Process-level wired dependencies stored on `app.state.container`."""

    settings: Settings
    gmail_oauth_settings: GmailOAuthSettings
    jev_settings: JevSettings
    email_settings: EmailSettings
    owner_auth: OwnerAuthService
    db_health: DatabaseHealthChecker
    news_service: NewsService
    email_service: EmailService
    jobs_service: JobsService
    chat_service: ChatService
    cv_service: CvService
    news_facade: NewsFacade | None = None
    email_facade: EmailFacade | None = None
    jobs_facade: JobsFacade | None = None
    cv_facade: CvFacade | None = None
    email_drainer: EmailTriageDrainer | None = None
    news_scheduler: NewsSyncScheduler | None = None
    email_scheduler: EmailSyncScheduler | None = None
    jobs_scheduler: JobsSyncScheduler | None = None
    db_manager: DatabaseManager | None = None
    http_client: httpx.AsyncClient | None = None
    browser_runner: BrowserPageFetcher | None = None


def build_container(
    *,
    settings: Settings,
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
) -> AppContainer:
    """Instantiate infrastructure adapters unless overridden for tests."""
    owner_auth = OwnerAuthService(settings)
    is_test_env = settings.env == "test"
    resolved_llm = (
        llm_settings
        if llm_settings is not None
        else (LlmSettings(_env_file=None) if is_test_env else LlmSettings())
    )
    resolved_embedding = (
        embedding_settings
        if embedding_settings is not None
        else (EmbeddingSettings(_env_file=None) if is_test_env else EmbeddingSettings())
    )
    resolved_gmail_oauth = (
        gmail_oauth_settings
        if gmail_oauth_settings is not None
        else (GmailOAuthSettings(_env_file=None) if is_test_env else GmailOAuthSettings())
    )
    resolved_jev = (
        jev_settings
        if jev_settings is not None
        else (JevSettings(_env_file=None) if is_test_env else JevSettings())
    )
    resolved_email_settings = (
        email_settings
        if email_settings is not None
        else (EmailSettings(_env_file=None) if is_test_env else EmailSettings())
    )

    db_manager: DatabaseManager | None = None
    if (
        db_health is None
        or news_repository is None
        or email_repository is None
        or job_repository is None
    ):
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

    if email_repository is not None:
        resolved_email_repo: EmailRepository = email_repository
    else:
        assert db_manager is not None
        resolved_email_repo = SqlEmailRepository(db_manager.session_factory)

    if job_repository is not None:
        resolved_job_repo: JobsRepository = job_repository
    else:
        assert db_manager is not None
        resolved_job_repo = SqlJobRepository(db_manager.session_factory)

    http_client: httpx.AsyncClient | None = None
    if (
        news_fetchers is None
        or news_curator is None
        or news_embedder is None
        or source_url_validator is None
        or gmail_oauth_client is None
        or gmail_client is None
        or email_classifier is None
        or job_adapters is None
    ):
        http_client = httpx.AsyncClient(
            follow_redirects=False,
            timeout=httpx.Timeout(30.0),
        )

    secret_box = SecretBox(settings.effective_credential_secret)
    credential_store = OwnerScraperCredentialStore(
        repository=resolved_repo,
        secret_box=secret_box,
        owner_id=settings.owner_id,
    )

    owned_browser_runner: BrowserPageFetcher | None = None
    resolved_browser_fetcher: BrowserPageFetcher | None = browser_fetcher
    if resolved_browser_fetcher is None and (
        (news_fetchers is None and settings.news_playwright_enabled)
        or (job_adapters is None and settings.jobs_playwright_vn_fallback)
    ):
        owned_browser_runner = PlaywrightBrowserRunner(
            timeout_seconds=settings.news_playwright_timeout_seconds,
            domain_concurrency=settings.news_playwright_domain_concurrency,
            min_delay_seconds=settings.news_playwright_min_delay_seconds,
        )
        resolved_browser_fetcher = owned_browser_runner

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
            "youtube": YoutubeSourceFetcher(
                http_client=http_client,
                timeout_seconds=settings.news_fetch_timeout_seconds,
            ),
            "reddit": RedditSourceFetcher(
                http_client=http_client,
                timeout_seconds=settings.news_fetch_timeout_seconds,
                min_score=settings.news_reddit_min_score,
                min_comments=settings.news_reddit_min_comments,
                browser_fetcher=resolved_browser_fetcher,
                credential_store=credential_store,
            ),
            "x_kol": XKolSourceFetcher(
                browser_fetcher=resolved_browser_fetcher,
                credential_store=credential_store,
                min_likes=settings.news_x_min_likes,
                min_reposts=settings.news_x_min_reposts,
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

    resolved_interactive_x_login: XInteractiveLoginPort | None = interactive_x_login
    if (
        resolved_interactive_x_login is None
        and settings.env != "production"
        and settings.news_playwright_enabled
    ):
        resolved_interactive_x_login = PlaywrightInteractiveXLogin()

    news_service = NewsService(
        repository=resolved_repo,
        fetchers=resolved_fetchers,
        curator=resolved_curator,
        settings=settings,
        llm_settings=resolved_llm,
        embedder=resolved_embedder,
        embedding_settings=resolved_embedding,
        source_url_validator=resolved_validator,
        secret_box=secret_box,
        interactive_x_login=resolved_interactive_x_login,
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

    resolved_oauth_client: GmailOAuthClient
    if gmail_oauth_client is not None:
        resolved_oauth_client = gmail_oauth_client
    else:
        assert http_client is not None
        resolved_oauth_client = HttpGmailOAuthClient(
            settings=resolved_gmail_oauth,
            http_client=http_client,
        )

    resolved_gmail_client: GmailClient
    if gmail_client is not None:
        resolved_gmail_client = gmail_client
    else:
        assert http_client is not None
        resolved_gmail_client = HttpGmailClient(
            http_client=http_client,
            rate_per_min=settings.email_gmail_rate_per_min,
            timeout_seconds=resolved_gmail_oauth.timeout_seconds,
        )

    resolved_email_classifier: EmailClassifier
    if email_classifier is not None:
        resolved_email_classifier = email_classifier
    else:
        assert http_client is not None
        resolved_email_classifier = build_email_classifier(
            jev_settings=resolved_jev,
            llm_settings=resolved_llm,
            email_settings=resolved_email_settings,
            http_client=http_client,
        )

    email_drainer = EmailTriageDrainer(
        repository=resolved_email_repo,
        classifier=resolved_email_classifier,
        burst_size=settings.email_drain_burst,
        concurrency=settings.email_drain_concurrency,
        interval_seconds=float(settings.email_drain_interval_seconds),
    )

    email_service = EmailService(
        repository=resolved_email_repo,
        oauth_client=resolved_oauth_client,
        gmail_oauth_settings=resolved_gmail_oauth,
        secret_box=secret_box,
        gmail_client=resolved_gmail_client,
        sync_config=EmailSyncConfig(
            sync_limit=settings.email_sync_limit,
            fetch_more_limit=settings.email_fetch_more_limit,
            snippet_max_chars=settings.email_snippet_max_chars,
        ),
        drainer=email_drainer,
    )

    resolved_email_scheduler: EmailSyncScheduler | None = None
    if settings.email_scheduler_enabled:
        resolved_email_scheduler = (
            email_scheduler
            if email_scheduler is not None
            else EmailSyncScheduler(
                email_service=email_service,
                owner_id=settings.owner_id,
                owner_email=settings.owner_email,
                interval_seconds=float(settings.email_sync_interval_minutes) * 60.0,
                run_timeout_seconds=600.0,
            )
        )

    email_facade = EmailPublicFacade(email_service)

    resolved_job_adapters: Mapping[str, JobSourceAdapter]
    if job_adapters is not None:
        resolved_job_adapters = job_adapters
    else:
        assert http_client is not None
        proxies = settings.parsed_jobs_proxies
        resolved_job_adapters = {
            "linkedin": JobSpyAdapter(
                site_name="linkedin",
                timeout_seconds=settings.jobs_fetch_timeout_seconds,
                proxies=proxies,
            ),
            "indeed": JobSpyAdapter(
                site_name="indeed",
                timeout_seconds=settings.jobs_fetch_timeout_seconds,
                proxies=proxies,
            ),
            "ats": AtsJobSourceAdapter(
                timeout_seconds=settings.jobs_fetch_timeout_seconds,
                proxies=proxies,
            ),
            "topdev": TopDevAdapter(
                http_client=http_client,
                timeout_seconds=settings.jobs_fetch_timeout_seconds,
            ),
            "vietnamworks": VietnamWorksAdapter(
                http_client=http_client,
                timeout_seconds=settings.jobs_fetch_timeout_seconds,
            ),
            "itviec": ItViecAdapter(
                http_client=http_client,
                timeout_seconds=settings.jobs_fetch_timeout_seconds,
                browser_fetcher=(
                    resolved_browser_fetcher if settings.jobs_playwright_vn_fallback else None
                ),
            ),
        }

    jobs_service = JobsService(
        repository=resolved_job_repo,
        adapters=resolved_job_adapters,
        sync_config=JobsSyncConfig(
            max_age_days=settings.jobs_max_age_days,
            dedup_window_days=settings.jobs_dedup_window_days,
            fetch_timeout_seconds=settings.jobs_fetch_timeout_seconds,
            sync_timeout_seconds=settings.jobs_sync_timeout_seconds,
            results_per_board=settings.jobs_results_per_board,
        ),
        enricher=job_enricher,
        url_validator=job_url_validator,
    )
    jobs_facade = JobsPublicFacade(jobs_service)
    news_facade = NewsPublicFacade(news_service)

    resolved_chat_repo: ChatRepository
    if chat_repository is not None:
        resolved_chat_repo = chat_repository
    elif db_manager is not None:
        resolved_chat_repo = SqlChatRepository(db_manager.session_factory)
    else:
        resolved_chat_repo = InMemoryFallbackChatRepository()

    resolved_cv_repo: CvRepository
    if cv_repository is not None:
        resolved_cv_repo = cv_repository
    elif db_manager is not None:
        resolved_cv_repo = SqlCvRepository(db_manager.session_factory)
    else:
        resolved_cv_repo = InMemoryCvRepository()

    resolved_cv_rag: CvRagIndexerPort | None = cv_rag_indexer
    if resolved_cv_rag is None and db_manager is not None:
        resolved_cv_rag = RagMasterCvIndexer(async_engine=db_manager.engine)

    cv_service = CvService(
        repository=resolved_cv_repo,
        rag_indexer=resolved_cv_rag,
    )
    cv_facade = CvPublicFacade(cv_service)

    resolved_chat_runner: ChatAgentRunner
    if chat_agent_runner is not None:
        resolved_chat_runner = chat_agent_runner
    else:
        resolved_chat_runner = build_inprocess_chat_runner(
            owner_email=settings.owner_email,
            news_facade=news_facade,
            email_facade=email_facade,
            jobs_facade=jobs_facade,
            cv_facade=cv_facade,
            chat_repository=resolved_chat_repo,
            async_engine=db_manager.engine if db_manager is not None else None,
            checkpointer=chat_checkpointer,
        )

    chat_service = ChatService(
        repository=resolved_chat_repo,
        agent_runner=resolved_chat_runner,
    )

    resolved_jobs_scheduler: JobsSyncScheduler | None = None
    if settings.jobs_scheduler_enabled:
        resolved_jobs_scheduler = (
            jobs_scheduler
            if jobs_scheduler is not None
            else JobsSyncScheduler(
                jobs_service=jobs_service,
                owner_id=settings.owner_id,
                owner_email=settings.owner_email,
                interval_seconds=float(settings.jobs_sync_interval_minutes) * 60.0,
                run_timeout_seconds=settings.jobs_sync_timeout_seconds + 15.0,
            )
        )

    return AppContainer(
        settings=settings,
        gmail_oauth_settings=resolved_gmail_oauth,
        jev_settings=resolved_jev,
        email_settings=resolved_email_settings,
        owner_auth=owner_auth,
        db_health=resolved_health,
        news_service=news_service,
        email_service=email_service,
        jobs_service=jobs_service,
        chat_service=chat_service,
        cv_service=cv_service,
        news_facade=news_facade,
        email_facade=email_facade,
        jobs_facade=jobs_facade,
        cv_facade=cv_facade,
        email_drainer=email_drainer,
        news_scheduler=resolved_scheduler,
        email_scheduler=resolved_email_scheduler,
        jobs_scheduler=resolved_jobs_scheduler,
        db_manager=db_manager,
        http_client=http_client,
        browser_runner=owned_browser_runner,
    )


def get_settings(request: Request) -> Settings:
    """Resolve typed application settings from the process container."""
    return cast(AppContainer, request.app.state.container).settings


def get_gmail_oauth_settings(request: Request) -> GmailOAuthSettings:
    """Resolve GmailOAuthSettings from the process container."""
    return cast(AppContainer, request.app.state.container).gmail_oauth_settings


def get_owner_auth_service(request: Request) -> OwnerAuthService:
    """Resolve OwnerAuthService from the process container."""
    return cast(AppContainer, request.app.state.container).owner_auth


def get_db_health_checker(request: Request) -> DatabaseHealthChecker:
    """Resolve DatabaseHealthChecker from the process container."""
    return cast(AppContainer, request.app.state.container).db_health


def get_news_service(request: Request) -> NewsService:
    """Resolve NewsService from the process container."""
    return cast(AppContainer, request.app.state.container).news_service


def get_email_service(request: Request) -> EmailService:
    """Resolve EmailService from the process container."""
    return cast(AppContainer, request.app.state.container).email_service


def get_email_facade(request: Request) -> EmailFacade:
    """Resolve the read-only EmailFacade for cross-module and Phase 4 callers."""
    container = cast(AppContainer, request.app.state.container)
    if container.email_facade is not None:
        return container.email_facade
    return EmailPublicFacade(container.email_service)


def get_jobs_service(request: Request) -> JobsService:
    """Resolve JobsService from the process container."""
    return cast(AppContainer, request.app.state.container).jobs_service


def get_jobs_facade(request: Request) -> JobsFacade:
    """Resolve JobsFacade for cross-module and Phase 4 callers."""
    container = cast(AppContainer, request.app.state.container)
    if container.jobs_facade is not None:
        return container.jobs_facade
    return JobsPublicFacade(container.jobs_service)


def get_chat_service(request: Request) -> ChatService:
    """Resolve ChatService from the process container."""
    return cast(AppContainer, request.app.state.container).chat_service


def get_cv_service(request: Request) -> CvService:
    """Resolve CvService from the process container."""
    return cast(AppContainer, request.app.state.container).cv_service


def get_cv_facade(request: Request) -> CvFacade:
    """Resolve the read-only-Master-CV facade for cross-module callers."""
    container = cast(AppContainer, request.app.state.container)
    if container.cv_facade is not None:
        return container.cv_facade
    return CvPublicFacade(container.cv_service)
