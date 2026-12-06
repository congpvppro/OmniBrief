"""Application service owning `news` orchestration, Stage 1 dedup, and Daily Brief queries."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from time import monotonic
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx

from app.core.actor import ActorContext
from app.core.config import EmbeddingSettings, LlmSettings, Settings
from app.core.crypto import CredentialDecryptionError, SecretBox
from app.core.errors import (
    EmbeddingUpstreamError,
    LlmNotConfiguredError,
    LlmRateLimitError,
    LlmUpstreamError,
    SyncTimeoutError,
)
from app.core.logging import log_event
from app.infrastructure.browser.x_interactive_login import (
    InteractiveDisplayUnavailableError,
    XInteractiveLoginPort,
)
from app.infrastructure.http_safety import (
    HostResolver,
    UnsafeOutboundUrlError,
    safe_http_get,
    validate_outbound_url,
)
from app.modules.news.domain import (
    DEFAULT_NEWS_SOURCES,
    canonicalize_url,
    hamming_distance,
    is_within_freshness_window,
    normalize_reddit_source_url,
    normalize_x_kol_source_url,
    normalize_youtube_source_url,
    sanitize_article_body,
)
from app.modules.news.errors import (
    ArticleNotFoundError,
    InteractiveLoginFailedError,
    InteractiveLoginUnavailableError,
    InvalidScraperCredentialError,
    InvalidTimezoneError,
    SourceNotFoundError,
    UnsafeSourceUrlError,
)
from app.modules.news.fetchers.common import ScraperReauthRequiredError
from app.modules.news.ports import (
    ArticleCurator,
    ArticleEmbedder,
    ArticleRecord,
    BriefDateCount,
    BriefFacets,
    CredentialStatusType,
    CurationInput,
    FetchedCandidate,
    IngestionRunRecord,
    NewArticleData,
    NewSourceData,
    NewsRepository,
    ScraperCredentialRecord,
    ScraperProvider,
    SourceFetcher,
    SourceRecord,
    SourceType,
    SourceUrlValidator,
    StoredScraperCredential,
    SyncExecutionResult,
    SyncTriggerType,
)

logger = logging.getLogger("omnibrief.news.service")
_IANA_TZ_PATTERN = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")


def resolve_timezone(tz_name: str | None, *, default_tz: str) -> tuple[str, ZoneInfo]:
    """Validate an optional IANA timezone name against `ZoneInfo`, falling back to default."""
    if tz_name is None:
        return default_tz, ZoneInfo(default_tz)
    candidate = tz_name.strip()
    if not candidate or len(candidate) > 64 or not _IANA_TZ_PATTERN.match(candidate):
        raise InvalidTimezoneError("Timezone must be a valid IANA timezone identifier.")
    try:
        return candidate, ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidTimezoneError(f"Unknown IANA timezone: {candidate}") from exc


class OutboundSourceUrlValidator:
    """Validate custom Source URLs against SSRF before persistence, including redirect hops."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient | None = None,
        host_resolver: HostResolver | None = None,
        timeout_seconds: float = 10.0,
    ) -> None:
        self._http_client = http_client
        self._host_resolver = host_resolver
        self._timeout_seconds = timeout_seconds

    async def validate(self, raw_url: str) -> str:
        checked = await validate_outbound_url(raw_url, host_resolver=self._host_resolver)
        if self._http_client is not None:
            try:
                await safe_http_get(
                    self._http_client,
                    checked,
                    timeout_seconds=self._timeout_seconds,
                    headers={"User-Agent": "OmniBrief/0.1 (+https://omnibrief.local)"},
                    host_resolver=self._host_resolver,
                )
            except httpx.HTTPError:
                # Initial URL already passed scheme/host/DNS validation; transient upstream
                # failures are handled during sync while SSRF redirect hops raise above.
                pass
        return checked


class OwnerScraperCredentialStore:
    """Repository-backed encrypted cookie store bound to the configured Owner (`ING-04`)."""

    def __init__(
        self,
        *,
        repository: NewsRepository,
        secret_box: SecretBox,
        owner_id: UUID,
    ) -> None:
        self._repository = repository
        self._secret_box = secret_box
        self._owner_id = owner_id

    async def load_cookies(self, provider: ScraperProvider) -> list[dict[str, object]]:
        stored = await self._repository.get_scraper_credential(
            owner_id=self._owner_id,
            provider=provider,
        )
        if stored is None:
            return []
        try:
            payload = self._secret_box.decrypt_json(stored.encrypted_payload)
        except CredentialDecryptionError:
            await self.mark_reauth_required(
                provider,
                reason="Stored scraper credentials could not be decrypted; please re-save cookies.",
            )
            return []
        raw_cookies = payload.get("cookies")
        if not isinstance(raw_cookies, list):
            return []
        return [dict(item) for item in raw_cookies if isinstance(item, dict)]

    async def mark_reauth_required(self, provider: ScraperProvider, *, reason: str) -> None:
        await self._repository.update_scraper_credential_status(
            owner_id=self._owner_id,
            provider=provider,
            status="reauth_required",
            status_detail=reason[:500],
        )

    async def mark_verified(self, provider: ScraperProvider) -> None:
        await self._repository.update_scraper_credential_status(
            owner_id=self._owner_id,
            provider=provider,
            status="connected",
            status_detail=None,
            last_verified_at=datetime.now(UTC),
        )


def _normalize_cookie_payload(
    provider: ScraperProvider,
    cookies: Sequence[Mapping[str, object]],
) -> list[dict[str, object]]:
    default_domain = ".x.com" if provider == "x" else ".reddit.com"
    normalized: list[dict[str, object]] = []
    for raw in cookies:
        raw_name = raw.get("name")
        raw_value = raw.get("value")
        if not isinstance(raw_name, str) or not isinstance(raw_value, str):
            raise InvalidScraperCredentialError("Each cookie must specify string name and value.")
        name = raw_name.strip()
        value = raw_value.strip()
        if not name or not value:
            raise InvalidScraperCredentialError("Cookie name and value must not be blank.")
        domain = raw.get("domain")
        resolved_domain = (
            domain.strip() if isinstance(domain, str) and domain.strip() else default_domain
        )
        path = raw.get("path")
        resolved_path = path.strip() if isinstance(path, str) and path.strip() else "/"
        entry: dict[str, object] = {
            "name": name,
            "value": value,
            "domain": resolved_domain,
            "path": resolved_path,
        }
        if isinstance(raw.get("secure"), bool):
            entry["secure"] = raw["secure"]
        if isinstance(raw.get("httpOnly"), bool):
            entry["httpOnly"] = raw["httpOnly"]
        same_site = raw.get("sameSite")
        if isinstance(same_site, str) and same_site in {"Strict", "Lax", "None"}:
            entry["sameSite"] = same_site
        normalized.append(entry)

    if not normalized:
        raise InvalidScraperCredentialError("At least one cookie must be provided.")
    if provider == "x":
        names = {str(item["name"]) for item in normalized}
        if not {"auth_token", "ct0"}.issubset(names):
            raise InvalidScraperCredentialError(
                "X credentials require both `auth_token` and `ct0` cookies."
            )
    return normalized


def _to_public_credential_summary(
    provider: ScraperProvider,
    stored: StoredScraperCredential | None,
) -> ScraperCredentialRecord:
    if stored is None:
        return ScraperCredentialRecord(
            provider=provider,
            status="not_configured",
            status_detail=None,
            cookie_count=0,
            last_verified_at=None,
            updated_at=None,
        )
    status: CredentialStatusType = (
        "reauth_required" if stored.status == "reauth_required" else "connected"
    )
    return ScraperCredentialRecord(
        provider=provider,
        status=status,
        status_detail=stored.status_detail,
        cookie_count=stored.cookie_count,
        last_verified_at=stored.last_verified_at,
        updated_at=stored.updated_at,
    )


class NewsService:
    """Authoritative business boundary for AI News ingestion, curation, and retrieval."""

    def __init__(
        self,
        *,
        repository: NewsRepository,
        fetchers: Mapping[str, SourceFetcher],
        curator: ArticleCurator,
        settings: Settings,
        llm_settings: LlmSettings,
        embedder: ArticleEmbedder | None = None,
        embedding_settings: EmbeddingSettings | None = None,
        source_url_validator: SourceUrlValidator | None = None,
        secret_box: SecretBox | None = None,
        interactive_x_login: XInteractiveLoginPort | None = None,
        rate_limit_default_cooldown_seconds: float = 15.0,
        rate_limit_min_cooldown_seconds: float = 5.0,
        rate_limit_max_cooldown_seconds: float = 45.0,
        max_rate_limit_rounds: int = 6,
        curation_reserve_seconds: float = 20.0,
    ) -> None:
        self._repository = repository
        self._fetchers = dict(fetchers)
        self._curator = curator
        self._settings = settings
        self._llm_settings = llm_settings
        self._embedder = embedder
        self._embedding_settings = embedding_settings
        self._source_url_validator = (
            source_url_validator
            if source_url_validator is not None
            else OutboundSourceUrlValidator()
        )
        self._secret_box = (
            secret_box
            if secret_box is not None
            else SecretBox(settings.effective_credential_secret)
        )
        self._interactive_x_login = interactive_x_login
        self._interactive_login_lock = asyncio.Lock()
        self._rate_limit_default_cooldown_seconds = rate_limit_default_cooldown_seconds
        self._rate_limit_min_cooldown_seconds = rate_limit_min_cooldown_seconds
        self._rate_limit_max_cooldown_seconds = rate_limit_max_cooldown_seconds
        self._max_rate_limit_rounds = max_rate_limit_rounds
        self._curation_reserve_seconds = curation_reserve_seconds
        self._live_progress: dict[UUID, tuple[int, int, str]] = {}
        self._background_sync_tasks: set[asyncio.Task[None]] = set()

    async def seed_default_sources(self) -> int:
        """Populate pre-selected curated AI news and multi-source feeds idempotently."""
        return await self._repository.seed_default_sources(DEFAULT_NEWS_SOURCES)

    async def list_sources(self, *, actor: ActorContext) -> list[SourceRecord]:
        """List all configured AI News Sources."""
        _ = actor
        return await self._repository.list_sources()

    async def create_source(
        self,
        *,
        actor: ActorContext,
        name: str,
        url: str,
        category: str = "Custom RSS",
        source_type: SourceType = "rss",
        is_enabled: bool = True,
    ) -> SourceRecord:
        """Validate custom Source URL against SSRF, canonicalize it, and persist."""
        canonical_url = await self._validate_and_canonicalize_source_url(
            url, source_type=source_type
        )
        created = await self._repository.create_source(
            NewSourceData(
                name=name.strip(),
                source_type=source_type,
                url=canonical_url,
                category=category.strip() or "Custom RSS",
                is_enabled=is_enabled,
                config_json={"origin": "custom"},
            )
        )
        log_event(
            logger,
            logging.INFO,
            "news_source_created",
            actor_id=str(actor.user_id),
            source_id=str(created.id),
            source_type=created.source_type,
        )
        return created

    async def list_scraper_credentials(
        self, *, actor: ActorContext
    ) -> list[ScraperCredentialRecord]:
        """List non-secret authentication state for supported cookie-gated providers."""
        stored_items = await self._repository.list_scraper_credentials(owner_id=actor.user_id)
        by_provider = {item.provider: item for item in stored_items}
        providers: tuple[ScraperProvider, ...] = ("x", "reddit")
        return [
            _to_public_credential_summary(provider, by_provider.get(provider))
            for provider in providers
        ]

    async def save_scraper_credentials(
        self,
        *,
        actor: ActorContext,
        provider: ScraperProvider,
        cookies: Sequence[Mapping[str, object]],
    ) -> ScraperCredentialRecord:
        """Encrypt and persist scraper cookies for the authenticated Owner (`ING-04`)."""
        normalized_cookies = _normalize_cookie_payload(provider, cookies)
        encrypted_payload = self._secret_box.encrypt_json({"cookies": normalized_cookies})
        stored = await self._repository.upsert_scraper_credential(
            owner_id=actor.user_id,
            provider=provider,
            encrypted_payload=encrypted_payload,
            cookie_count=len(normalized_cookies),
            status="connected",
            status_detail=None,
            last_verified_at=None,
        )
        log_event(
            logger,
            logging.INFO,
            "news_scraper_credentials_saved",
            actor_id=str(actor.user_id),
            provider=provider,
            cookie_count=len(normalized_cookies),
        )
        return _to_public_credential_summary(provider, stored)

    async def delete_scraper_credentials(
        self,
        *,
        actor: ActorContext,
        provider: ScraperProvider,
    ) -> None:
        """Delete encrypted scraper cookies for the specified provider."""
        await self._repository.delete_scraper_credential(owner_id=actor.user_id, provider=provider)
        log_event(
            logger,
            logging.INFO,
            "news_scraper_credentials_deleted",
            actor_id=str(actor.user_id),
            provider=provider,
        )

    async def start_interactive_x_login(
        self,
        *,
        actor: ActorContext,
        timeout_seconds: float = 180.0,
    ) -> ScraperCredentialRecord:
        """Open a headed local browser to log into X and save encrypted cookies."""
        if self._settings.env == "production" or self._interactive_x_login is None:
            raise InteractiveLoginUnavailableError(
                "Interactive browser sign-in is only available in local development when "
                "Playwright is enabled."
            )
        if self._interactive_login_lock.locked():
            raise InteractiveLoginFailedError(
                "An interactive X browser sign-in window is already open."
            )

        async with self._interactive_login_lock:
            log_event(
                logger,
                logging.INFO,
                "news_interactive_x_login_started",
                actor_id=str(actor.user_id),
            )
            try:
                cookies = await self._interactive_x_login.capture(timeout_seconds=timeout_seconds)
            except InteractiveDisplayUnavailableError as exc:
                log_event(
                    logger,
                    logging.WARNING,
                    "news_interactive_x_login_unavailable",
                    actor_id=str(actor.user_id),
                    error_type=type(exc).__name__,
                )
                raise InteractiveLoginUnavailableError(str(exc)) from exc
            except (TimeoutError, RuntimeError) as exc:
                log_event(
                    logger,
                    logging.WARNING,
                    "news_interactive_x_login_failed",
                    actor_id=str(actor.user_id),
                    error_type=type(exc).__name__,
                    cause_type=type(exc.__cause__).__name__ if exc.__cause__ is not None else None,
                )
                raise InteractiveLoginFailedError(str(exc)) from exc
            return await self.save_scraper_credentials(
                actor=actor,
                provider="x",
                cookies=cookies,
            )

    async def update_source(
        self,
        *,
        actor: ActorContext,
        source_id: UUID,
        name: str | None = None,
        url: str | None = None,
        category: str | None = None,
        is_enabled: bool | None = None,
    ) -> SourceRecord:
        """Update a Source's state or metadata, re-validating any updated URL against SSRF."""
        canonical_url: str | None = None
        if url is not None:
            canonical_url = await self._validate_and_canonicalize_source_url(url)

        updated = await self._repository.update_source(
            source_id=source_id,
            name=name.strip() if name is not None else None,
            url=canonical_url,
            category=category.strip() if category is not None else None,
            is_enabled=is_enabled,
        )
        if updated is None:
            raise SourceNotFoundError("The requested Source does not exist.")
        log_event(
            logger,
            logging.INFO,
            "news_source_updated",
            actor_id=str(actor.user_id),
            source_id=str(updated.id),
            is_enabled=updated.is_enabled,
        )
        return updated

    async def delete_source(self, *, actor: ActorContext, source_id: UUID) -> None:
        """Delete a configured Source while preserving previously curated Articles."""
        deleted = await self._repository.delete_source(source_id=source_id)
        if not deleted:
            raise SourceNotFoundError("The requested Source does not exist.")
        log_event(
            logger,
            logging.INFO,
            "news_source_deleted",
            actor_id=str(actor.user_id),
            source_id=str(source_id),
        )

    async def _validate_and_canonicalize_source_url(
        self,
        raw_url: str,
        *,
        source_type: SourceType = "rss",
    ) -> str:
        cleaned = raw_url.strip()
        try:
            if source_type == "youtube":
                target = normalize_youtube_source_url(cleaned)
            elif source_type == "reddit":
                target = normalize_reddit_source_url(cleaned)
            elif source_type == "x_kol":
                target = normalize_x_kol_source_url(cleaned)
            else:
                target = cleaned
            await self._source_url_validator.validate(target)
            return canonicalize_url(target)
        except (UnsafeOutboundUrlError, ValueError) as exc:
            raise UnsafeSourceUrlError(str(exc)) from exc

    async def shutdown(self) -> None:
        """Cancel any active background sync tasks cleanly during application shutdown."""
        if not self._background_sync_tasks:
            return
        tasks = list(self._background_sync_tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _attach_live_progress(self, run: IngestionRunRecord) -> IngestionRunRecord:
        if run.status != "running":
            return run
        progress = self._live_progress.get(run.id)
        if progress is None:
            return run
        queued_count, processed_count, stage = progress
        return replace(
            run,
            queued_count=queued_count,
            processed_count=processed_count,
            progress_stage=stage,
        )

    def _compute_rate_limit_cooldown(self, retry_after_seconds: float | None) -> float:
        base = (
            retry_after_seconds
            if retry_after_seconds is not None and retry_after_seconds > 0
            else self._rate_limit_default_cooldown_seconds
        )
        return min(
            max(base, self._rate_limit_min_cooldown_seconds),
            self._rate_limit_max_cooldown_seconds,
        )

    async def start_background_sync(
        self,
        *,
        actor: ActorContext,
        trigger_type: SyncTriggerType = "manual",
    ) -> SyncExecutionResult:
        """Acquire the sync lock immediately and run ingestion/curation in the background."""
        if not bool(getattr(self._curator, "is_configured", True)):
            raise LlmNotConfiguredError(
                "LLM_API_KEY must be configured before curating news articles."
            )

        loop = asyncio.get_running_loop()
        ready_future: asyncio.Future[SyncExecutionResult] = loop.create_future()

        async def _runner() -> None:
            stale_after_seconds = max(self._settings.news_sync_timeout_seconds * 2.0, 300.0)
            try:
                async with self._repository.sync_execution_lock(
                    trigger_type=trigger_type,
                    stale_after_seconds=stale_after_seconds,
                ) as acquisition:
                    if acquisition.acquired:
                        self._live_progress[acquisition.run.id] = (0, 0, "fetching")
                    initial_result = SyncExecutionResult(
                        run=self._attach_live_progress(acquisition.run),
                        already_running=not acquisition.acquired,
                    )
                    if not ready_future.done():
                        ready_future.set_result(initial_result)
                    if not acquisition.acquired:
                        log_event(
                            logger,
                            logging.INFO,
                            "news_sync_skipped_already_running",
                            actor_id=str(actor.user_id),
                            trigger_type=trigger_type,
                            active_run_id=str(acquisition.run.id),
                        )
                        return
                    await self._execute_acquired_sync(
                        actor=actor,
                        trigger_type=trigger_type,
                        run=acquisition.run,
                    )
            except BaseException as exc:
                if not ready_future.done():
                    ready_future.set_exception(exc)
                    return
                if isinstance(exc, asyncio.CancelledError):
                    raise
                log_event(
                    logger,
                    logging.WARNING,
                    "news_background_sync_failed",
                    actor_id=str(actor.user_id),
                    error_type=type(exc).__name__,
                )

        task = asyncio.create_task(_runner(), name="omnibrief-background-news-sync")
        self._background_sync_tasks.add(task)
        task.add_done_callback(self._background_sync_tasks.discard)
        return await ready_future

    async def sync_sources(
        self,
        *,
        actor: ActorContext,
        trigger_type: SyncTriggerType = "manual",
    ) -> SyncExecutionResult:
        """Fetch enabled Sources under an exclusive lock, curate, and enforce retention."""
        stale_after_seconds = max(self._settings.news_sync_timeout_seconds * 2.0, 300.0)
        async with self._repository.sync_execution_lock(
            trigger_type=trigger_type,
            stale_after_seconds=stale_after_seconds,
        ) as acquisition:
            if not acquisition.acquired:
                log_event(
                    logger,
                    logging.INFO,
                    "news_sync_skipped_already_running",
                    actor_id=str(actor.user_id),
                    trigger_type=trigger_type,
                    active_run_id=str(acquisition.run.id),
                )
                return SyncExecutionResult(
                    run=self._attach_live_progress(acquisition.run),
                    already_running=True,
                )

            return await self._execute_acquired_sync(
                actor=actor,
                trigger_type=trigger_type,
                run=acquisition.run,
            )

    async def _curate_one(
        self, cand: FetchedCandidate
    ) -> tuple[FetchedCandidate, NewArticleData | None]:
        result = await self._curator.curate(
            CurationInput(
                title=cand.title,
                source_name=cand.source_name,
                published_at=cand.published_at,
                raw_content=cand.raw_content,
            )
        )
        if not result.should_persist:
            return cand, None
        return (
            cand,
            NewArticleData(
                source_id=cand.source_id,
                source_type=cand.source_type,
                source_name=cand.source_name,
                canonical_url=cand.canonical_url,
                url_hash=cand.url_hash,
                simhash=cand.simhash,
                title=cand.title,
                raw_content=cand.raw_content,
                summary=result.summary,
                long_summary=result.long_summary,
                tags=result.tags,
                importance_score=result.importance_score,
                published_at=cand.published_at,
                fetched_at=cand.fetched_at,
                metadata_json=cand.metadata_json,
            ),
        )

    async def _run_curation_chunk(
        self,
        chunk: list[FetchedCandidate],
        *,
        timeout_seconds: float,
    ) -> tuple[
        list[
            tuple[FetchedCandidate, tuple[FetchedCandidate, NewArticleData | None] | BaseException]
        ],
        list[FetchedCandidate],
    ]:
        """Run one curation chunk within the deadline, returning outcomes and timed-out items."""
        tasks_with_cands = [(asyncio.create_task(self._curate_one(cand)), cand) for cand in chunk]
        all_tasks = [task for task, _ in tasks_with_cands]
        try:
            done, pending_tasks = await asyncio.wait(
                all_tasks,
                timeout=max(0.001, timeout_seconds),
            )
        except asyncio.CancelledError:
            for task in all_tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*all_tasks, return_exceptions=True)
            raise

        timed_out: list[FetchedCandidate] = []
        if pending_tasks:
            for task in pending_tasks:
                task.cancel()
            await asyncio.gather(*pending_tasks, return_exceptions=True)
            timed_out = [cand for task, cand in tasks_with_cands if task in pending_tasks]

        outcomes: list[
            tuple[FetchedCandidate, tuple[FetchedCandidate, NewArticleData | None] | BaseException]
        ] = []
        for task, cand in tasks_with_cands:
            if task not in done:
                continue
            try:
                outcomes.append((cand, task.result()))
            except BaseException as exc:
                outcomes.append((cand, exc))
        return outcomes, timed_out

    async def _execute_acquired_sync(
        self,
        *,
        actor: ActorContext,
        trigger_type: SyncTriggerType,
        run: IngestionRunRecord,
    ) -> SyncExecutionResult:
        """Run fetch, Stage 1 dedup, progressive chunked curation/persistence, and retention."""
        now = datetime.now(UTC)
        fetched_count = 0
        deduplicated_count = 0
        dropped_count = 0
        failed_count = 0
        curated_count = 0
        self._live_progress[run.id] = (0, 0, "fetching")

        try:
            async with asyncio.timeout(self._settings.news_sync_timeout_seconds):
                sync_started = monotonic()
                reserve = min(
                    self._curation_reserve_seconds,
                    self._settings.news_sync_timeout_seconds * 0.25,
                )
                curation_deadline = sync_started + max(
                    0.05, self._settings.news_sync_timeout_seconds - reserve
                )

                enabled_types = list(self._fetchers.keys())
                sources = await self._repository.list_enabled_sources(source_types=enabled_types)
                raw_candidates: list[FetchedCandidate] = []
                touched_source_ids: list[UUID] = []

                for source in sources:
                    fetcher = self._fetchers.get(source.source_type)
                    if fetcher is None:
                        continue
                    try:
                        items = await fetcher.fetch(
                            source,
                            max_candidates=self._settings.news_max_candidates_per_source,
                        )
                        raw_candidates.extend(items)
                        touched_source_ids.append(source.id)
                    except ScraperReauthRequiredError as exc:
                        failed_count += 1
                        log_event(
                            logger,
                            logging.WARNING,
                            "news_source_reauth_required",
                            source_id=str(source.id),
                            source_type=source.source_type,
                            provider=exc.provider,
                        )
                    except Exception as exc:
                        failed_count += 1
                        log_event(
                            logger,
                            logging.WARNING,
                            "news_source_fetch_failed",
                            source_id=str(source.id),
                            source_type=source.source_type,
                            error_type=type(exc).__name__,
                        )

                fetched_count = len(raw_candidates)
                lookback_hours = max(168, self._settings.news_freshness_hours)
                since_utc = now - timedelta(hours=lookback_hours)
                recent_fps = await self._repository.list_recent_fingerprints(
                    since_utc=since_utc,
                    limit=5000,
                )
                seen_url_hashes: set[str] = {fp.url_hash for fp in recent_fps}
                seen_simhashes: list[int] = [fp.simhash for fp in recent_fps]

                unique_fresh: list[FetchedCandidate] = []
                for candidate in raw_candidates:
                    if not is_within_freshness_window(
                        candidate.published_at,
                        now=now,
                        freshness_hours=self._settings.news_freshness_hours,
                    ):
                        dropped_count += 1
                        continue

                    if candidate.url_hash in seen_url_hashes or any(
                        hamming_distance(candidate.simhash, existing_sim)
                        <= self._settings.news_simhash_max_distance
                        for existing_sim in seen_simhashes
                    ):
                        deduplicated_count += 1
                        continue

                    seen_url_hashes.add(candidate.url_hash)
                    seen_simhashes.append(candidate.simhash)
                    unique_fresh.append(candidate)

                curation_batch = unique_fresh[: self._settings.news_max_curations_per_run]
                if len(unique_fresh) > len(curation_batch):
                    dropped_count += len(unique_fresh) - len(curation_batch)

                queued_count = len(curation_batch)
                processed_count = 0
                self._live_progress[run.id] = (queued_count, processed_count, "curating")
                await self._repository.update_ingestion_run_progress(
                    run.id,
                    fetched_count=fetched_count,
                    deduplicated_count=deduplicated_count,
                    curated_count=curated_count,
                    dropped_count=dropped_count,
                    failed_count=failed_count,
                )

                pending: list[FetchedCandidate] = list(curation_batch)
                chunk_size = max(1, min(self._llm_settings.max_concurrency, 4))
                rate_limit_rounds = 0
                sources_marked = False

                while pending:
                    remaining_budget = curation_deadline - monotonic()
                    if remaining_budget <= 0:
                        dropped_count += len(pending)
                        log_event(
                            logger,
                            logging.WARNING,
                            "news_curation_budget_exhausted",
                            run_id=str(run.id),
                            dropped_remaining=len(pending),
                            curated_so_far=curated_count,
                        )
                        break

                    chunk = pending[:chunk_size]
                    pending = pending[chunk_size:]

                    outcomes, timed_out = await self._run_curation_chunk(
                        chunk,
                        timeout_seconds=remaining_budget,
                    )

                    chunk_to_insert: list[NewArticleData] = []
                    rate_limited_in_chunk: list[FetchedCandidate] = []
                    max_retry_after: float | None = None

                    for cand, outcome in outcomes:
                        if isinstance(outcome, asyncio.CancelledError):
                            raise outcome
                        if isinstance(outcome, LlmNotConfiguredError):
                            raise outcome
                        if isinstance(outcome, LlmRateLimitError):
                            rate_limited_in_chunk.append(cand)
                            if outcome.retry_after_seconds is not None:
                                max_retry_after = (
                                    outcome.retry_after_seconds
                                    if max_retry_after is None
                                    else max(max_retry_after, outcome.retry_after_seconds)
                                )
                            continue
                        if isinstance(outcome, BaseException):
                            failed_count += 1
                            processed_count += 1
                            log_event(
                                logger,
                                logging.WARNING,
                                "news_candidate_curation_failed",
                                error_type=type(outcome).__name__,
                                is_upstream=isinstance(outcome, LlmUpstreamError),
                            )
                            continue

                        _, article_data = outcome
                        processed_count += 1
                        if article_data is None:
                            dropped_count += 1
                        else:
                            chunk_to_insert.append(article_data)

                    if chunk_to_insert:
                        self._live_progress[run.id] = (
                            queued_count,
                            processed_count,
                            "persisting",
                        )
                        embedded_chunk = await self._attach_embeddings(chunk_to_insert)
                        persist_result = await self._repository.insert_articles_and_mark_sources(
                            articles=embedded_chunk,
                            touched_source_ids=touched_source_ids if not sources_marked else (),
                            fetched_at=now,
                        )
                        sources_marked = True
                        curated_count += len(persist_result.inserted)
                        deduplicated_count += persist_result.merged_count

                    if timed_out:
                        dropped_count += len(timed_out) + len(pending)
                        log_event(
                            logger,
                            logging.WARNING,
                            "news_curation_budget_exhausted",
                            run_id=str(run.id),
                            dropped_remaining=len(timed_out) + len(pending),
                            curated_so_far=curated_count,
                        )
                        pending = []
                        await self._repository.update_ingestion_run_progress(
                            run.id,
                            fetched_count=fetched_count,
                            deduplicated_count=deduplicated_count,
                            curated_count=curated_count,
                            dropped_count=dropped_count,
                            failed_count=failed_count,
                        )
                        break

                    self._live_progress[run.id] = (queued_count, processed_count, "curating")
                    await self._repository.update_ingestion_run_progress(
                        run.id,
                        fetched_count=fetched_count,
                        deduplicated_count=deduplicated_count,
                        curated_count=curated_count,
                        dropped_count=dropped_count,
                        failed_count=failed_count,
                    )

                    if rate_limited_in_chunk:
                        rate_limit_rounds += 1
                        cooldown = self._compute_rate_limit_cooldown(max_retry_after)
                        remaining_after_chunk = curation_deadline - monotonic()
                        if (
                            rate_limit_rounds <= self._max_rate_limit_rounds
                            and remaining_after_chunk > 1.0
                        ):
                            pending = [*rate_limited_in_chunk, *pending]
                            sleep_seconds = min(cooldown, max(0.0, remaining_after_chunk - 0.5))
                            if sleep_seconds > 0:
                                self._live_progress[run.id] = (
                                    queued_count,
                                    processed_count,
                                    "cooldown",
                                )
                                log_event(
                                    logger,
                                    logging.INFO,
                                    "news_curation_rate_limit_cooldown",
                                    run_id=str(run.id),
                                    cooldown_seconds=round(sleep_seconds, 2),
                                    rate_limit_round=rate_limit_rounds,
                                    remaining_candidates=len(pending),
                                )
                                await asyncio.sleep(sleep_seconds)
                                self._live_progress[run.id] = (
                                    queued_count,
                                    processed_count,
                                    "curating",
                                )
                        else:
                            failed_count += len(rate_limited_in_chunk) + len(pending)
                            processed_count += len(rate_limited_in_chunk) + len(pending)
                            log_event(
                                logger,
                                logging.WARNING,
                                "news_curation_rate_limit_exhausted",
                                run_id=str(run.id),
                                failed_rate_limited=len(rate_limited_in_chunk) + len(pending),
                                rate_limit_rounds=rate_limit_rounds,
                            )
                            pending = []
                            await self._repository.update_ingestion_run_progress(
                                run.id,
                                fetched_count=fetched_count,
                                deduplicated_count=deduplicated_count,
                                curated_count=curated_count,
                                dropped_count=dropped_count,
                                failed_count=failed_count,
                            )
                            break

                if not sources_marked and touched_source_ids:
                    await self._repository.insert_articles_and_mark_sources(
                        articles=[],
                        touched_source_ids=touched_source_ids,
                        fetched_at=now,
                    )

                await self.purge_expired_articles(actor=actor, now=now)

                completed = await self._repository.complete_ingestion_run(
                    run.id,
                    fetched_count=fetched_count,
                    deduplicated_count=deduplicated_count,
                    curated_count=curated_count,
                    dropped_count=dropped_count,
                    failed_count=failed_count,
                )
                log_event(
                    logger,
                    logging.INFO,
                    "news_sync_completed",
                    actor_id=str(actor.user_id),
                    trigger_type=trigger_type,
                    run_id=str(completed.id),
                    fetched_count=fetched_count,
                    deduplicated_count=deduplicated_count,
                    curated_count=curated_count,
                    dropped_count=dropped_count,
                    failed_count=failed_count,
                )
                return SyncExecutionResult(run=completed, already_running=False)

        except asyncio.CancelledError:
            await self._safe_fail_run(
                run.id,
                error_summary="Sync cancelled during shutdown.",
                fetched_count=fetched_count,
                deduplicated_count=deduplicated_count,
                curated_count=curated_count,
                dropped_count=dropped_count,
                failed_count=failed_count,
            )
            raise
        except LlmNotConfiguredError as exc:
            await self._repository.fail_ingestion_run(
                run.id,
                error_summary="LLM_API_KEY is not configured.",
                fetched_count=fetched_count,
                deduplicated_count=deduplicated_count,
                curated_count=curated_count,
                dropped_count=dropped_count,
                failed_count=failed_count,
            )
            raise exc
        except TimeoutError as exc:
            await self._repository.fail_ingestion_run(
                run.id,
                error_summary="SyncTimeoutError",
                fetched_count=fetched_count,
                deduplicated_count=deduplicated_count,
                curated_count=curated_count,
                dropped_count=dropped_count,
                failed_count=failed_count,
            )
            raise SyncTimeoutError("News sync exceeded its maximum execution time.") from exc
        except Exception as exc:
            await self._repository.fail_ingestion_run(
                run.id,
                error_summary=type(exc).__name__,
                fetched_count=fetched_count,
                deduplicated_count=deduplicated_count,
                curated_count=curated_count,
                dropped_count=dropped_count,
                failed_count=failed_count,
            )
            raise
        finally:
            self._live_progress.pop(run.id, None)

    async def _safe_fail_run(
        self,
        run_id: UUID,
        *,
        error_summary: str,
        fetched_count: int,
        deduplicated_count: int,
        curated_count: int,
        dropped_count: int,
        failed_count: int,
    ) -> None:
        try:
            await asyncio.shield(
                self._repository.fail_ingestion_run(
                    run_id,
                    error_summary=error_summary,
                    fetched_count=fetched_count,
                    deduplicated_count=deduplicated_count,
                    curated_count=curated_count,
                    dropped_count=dropped_count,
                    failed_count=failed_count,
                )
            )
        except Exception as exc:
            log_event(
                logger,
                logging.WARNING,
                "news_sync_cancel_cleanup_failed",
                run_id=str(run_id),
                error_type=type(exc).__name__,
            )

    async def purge_expired_articles(
        self,
        *,
        actor: ActorContext,
        retention_days: int | None = None,
        now: datetime | None = None,
    ) -> int:
        """Delete curated Articles older than `retention_days` and log audit counts."""
        days = retention_days if retention_days is not None else self._settings.news_retention_days
        reference_now = now if now is not None else datetime.now(UTC)
        cutoff_utc = reference_now - timedelta(days=days)
        deleted_count = await self._repository.purge_expired_articles(cutoff_utc=cutoff_utc)
        log_event(
            logger,
            logging.INFO,
            "news_retention_purge_completed",
            actor_id=str(actor.user_id),
            retention_days=days,
            cutoff_utc=cutoff_utc.isoformat(),
            deleted_count=deleted_count,
        )
        return deleted_count

    async def _attach_embeddings(self, articles: list[NewArticleData]) -> list[NewArticleData]:
        if not articles:
            return articles
        if self._embedder is None or not self._embedder.is_enabled:
            log_event(
                logger,
                logging.INFO,
                "news_stage2_dedup_skipped",
                reason="embedding_not_configured",
                article_count=len(articles),
            )
            return articles

        concurrency = (
            self._embedding_settings.max_concurrency if self._embedding_settings is not None else 4
        )
        semaphore = asyncio.Semaphore(concurrency)
        embedder = self._embedder

        async def _embed_one(article: NewArticleData) -> NewArticleData:
            async with semaphore:
                try:
                    vector = await embedder.embed_article(
                        summary=article.summary,
                        tags=article.tags,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log_event(
                        logger,
                        logging.WARNING,
                        "news_article_embedding_failed",
                        error_type=type(exc).__name__,
                        is_upstream=isinstance(exc, EmbeddingUpstreamError),
                    )
                    return article
                if vector is None:
                    return article
                return replace(article, embedding=tuple(vector))

        return list(await asyncio.gather(*(_embed_one(item) for item in articles)))

    async def get_latest_sync_run(self, *, actor: ActorContext) -> IngestionRunRecord | None:
        _ = actor
        latest = await self._repository.get_latest_ingestion_run()
        return self._attach_live_progress(latest) if latest is not None else None

    async def list_brief_dates(
        self,
        *,
        actor: ActorContext,
        tz_name: str | None = None,
        limit: int = 30,
    ) -> tuple[str, list[BriefDateCount]]:
        _ = actor
        resolved_tz, _ = resolve_timezone(tz_name, default_tz=self._settings.timezone)
        bounded_limit = max(1, min(limit, 90))
        buckets = await self._repository.list_brief_dates(tz_name=resolved_tz, limit=bounded_limit)
        return resolved_tz, buckets

    async def get_daily_brief(
        self,
        *,
        actor: ActorContext,
        brief_date: date | None = None,
        tz_name: str | None = None,
        source_type: str | None = None,
        category: str | None = None,
        source_id: UUID | None = None,
        tag: str | None = None,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[date, str, list[ArticleRecord], int, BriefFacets]:
        _ = actor
        resolved_tz, owner_tz = resolve_timezone(tz_name, default_tz=self._settings.timezone)
        now_utc = datetime.now(UTC)

        if brief_date is not None:
            target_date = brief_date
            start_local = datetime.combine(target_date, time.min, tzinfo=owner_tz)
            start_utc = start_local.astimezone(UTC)
            end_utc = (start_local + timedelta(days=1)).astimezone(UTC)
        else:
            target_date = now_utc.astimezone(owner_tz).date()
            start_utc = now_utc - timedelta(hours=self._settings.news_freshness_hours)
            end_utc = now_utc + timedelta(minutes=5)

        bounded_limit = max(1, min(limit, 100))
        bounded_offset = max(0, min(offset, 10_000))
        bounded_query = query.strip()[:200] if query else None

        articles, total = await self._repository.list_articles_for_window(
            start_utc=start_utc,
            end_utc=end_utc,
            limit=bounded_limit,
            offset=bounded_offset,
            source_type=source_type,
            category=category.strip() if category else None,
            source_id=source_id,
            tag=tag.strip() if tag else None,
            query=bounded_query,
        )
        facets = await self._repository.get_brief_facets(start_utc=start_utc, end_utc=end_utc)
        return target_date, resolved_tz, articles, total, facets

    async def get_article_detail(self, *, actor: ActorContext, article_id: UUID) -> ArticleRecord:
        _ = actor
        article = await self._repository.get_article_by_id(article_id)
        if article is None:
            raise ArticleNotFoundError("The requested article does not exist.")
        cleaned_body = sanitize_article_body(article.raw_content)
        return replace(article, raw_content=cleaned_body)

    async def search_articles(
        self, *, actor: ActorContext, query: str, limit: int = 10
    ) -> list[ArticleRecord]:
        _ = actor
        bounded_limit = max(1, min(limit, 50))
        if not query.strip():
            return []
        return await self._repository.search_articles(query=query, limit=bounded_limit)

    async def list_trending_repos(
        self, *, actor: ActorContext, limit: int = 10
    ) -> list[ArticleRecord]:
        _ = actor
        bounded_limit = max(1, min(limit, 50))
        return await self._repository.list_trending_repos(limit=bounded_limit)
