"""Application service owning Gmail OAuth lifecycle, connection state, and email reads."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TypeVar
from uuid import UUID

import httpx

from app.core.actor import ActorContext
from app.core.config import GmailOAuthSettings
from app.core.crypto import CredentialDecryptionError, SecretBox
from app.core.logging import log_event
from app.modules.email.domain import (
    ConnectionStatus,
    EmailSyncMode,
    EmailSyncTriggerType,
    EmailTrayFilter,
    FeedbackKind,
    TopicName,
    TrayName,
    build_gmail_authorize_url,
    compute_pkce_challenge,
    generate_oauth_state,
    generate_pkce_verifier,
    sanitize_oauth_error_message,
)
from app.modules.email.drainer import EmailTriageDrainer
from app.modules.email.errors import (
    ClassifierNotConfiguredError,
    EmailNotFoundError,
    GmailApiError,
    GmailHistoryExpiredError,
    GmailInvalidGrantError,
    GmailNotConnectedError,
    GmailOAuthExchangeError,
    GmailOAuthNotConfiguredError,
    GmailReauthRequiredError,
    GmailUnauthorizedError,
)
from app.modules.email.oauth import OAuthStateCookieCodec
from app.modules.email.ports import (
    EmailConnectionRecord,
    EmailRepository,
    EmailStatsRecord,
    EmailSummaryRecord,
    EmailSyncExecutionResult,
    EmailSyncRunRecord,
    EmailTriageResetRecord,
    EmailTriageStateRecord,
    GmailClient,
    GmailHistoryPage,
    GmailMessageListPage,
    GmailOAuthClient,
    OAuthTokenBundle,
    UpsertEmailData,
)
from app.modules.email.sanitize import ParsedGmailMessage, parse_gmail_message

logger = logging.getLogger("omnibrief.email.service")
_TOKEN_REFRESH_SKEW = timedelta(seconds=60)
_SYNC_BATCH_SIZE = 10
_T = TypeVar("_T")


@dataclass(frozen=True)
class EmailSyncConfig:
    """Scoped sync limits injected into `EmailService` instead of global `Settings`."""

    sync_limit: int = 20
    fetch_more_limit: int = 100
    snippet_max_chars: int = 2000


@dataclass(frozen=True)
class EmailConnectionView:
    """Safe connection status view omitting encrypted token payloads."""

    status: ConnectionStatus
    gmail_address: str | None
    scopes: list[str]
    last_synced_at: datetime | None
    last_error: str | None
    oauth_configured: bool


def _serialize_token_bundle(bundle: OAuthTokenBundle) -> dict[str, object]:
    return {
        "access_token": bundle.access_token,
        "refresh_token": bundle.refresh_token,
        "expires_at_iso": bundle.expires_at_iso,
        "token_type": bundle.token_type,
        "scope": bundle.scope,
    }


def _deserialize_token_bundle(payload: dict[str, object]) -> OAuthTokenBundle:
    access_token = payload.get("access_token")
    refresh_token = payload.get("refresh_token")
    expires_at_iso = payload.get("expires_at_iso")
    token_type = payload.get("token_type")
    scope = payload.get("scope")
    if not isinstance(access_token, str) or not access_token:
        raise CredentialDecryptionError("Stored Gmail access token is missing.")
    return OAuthTokenBundle(
        access_token=access_token,
        refresh_token=refresh_token if isinstance(refresh_token, str) else None,
        expires_at_iso=expires_at_iso if isinstance(expires_at_iso, str) else None,
        token_type=token_type if isinstance(token_type, str) else "Bearer",
        scope=scope if isinstance(scope, str) else "",
    )


def _is_token_fresh(expires_at_iso: str | None) -> bool:
    if not expires_at_iso:
        return True
    try:
        expires_at = datetime.fromisoformat(expires_at_iso)
    except ValueError:
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at > (datetime.now(UTC) + _TOKEN_REFRESH_SKEW)


class EmailService:
    """Application service enforcing `ActorContext` ownership across email operations."""

    def __init__(
        self,
        *,
        repository: EmailRepository,
        oauth_client: GmailOAuthClient,
        gmail_oauth_settings: GmailOAuthSettings,
        secret_box: SecretBox,
        gmail_client: GmailClient | None = None,
        sync_config: EmailSyncConfig | None = None,
        drainer: EmailTriageDrainer | None = None,
    ) -> None:
        self._repository = repository
        self._oauth_client = oauth_client
        self._gmail_oauth_settings = gmail_oauth_settings
        self._secret_box = secret_box
        self._gmail_client = gmail_client
        self._sync_config = sync_config if sync_config is not None else EmailSyncConfig()
        self._drainer = drainer
        self._state_codec = OAuthStateCookieCodec(secret_box)
        self._background_sync_tasks: set[asyncio.Task[None]] = set()
        self._refresh_locks: dict[UUID, asyncio.Lock] = {}

    def _get_refresh_lock(self, owner_id: UUID) -> asyncio.Lock:
        lock = self._refresh_locks.get(owner_id)
        if lock is None:
            lock = asyncio.Lock()
            self._refresh_locks[owner_id] = lock
        return lock

    def _to_connection_view(self, record: EmailConnectionRecord | None) -> EmailConnectionView:
        if record is None:
            return EmailConnectionView(
                status="disconnected",
                gmail_address=None,
                scopes=[],
                last_synced_at=None,
                last_error=None,
                oauth_configured=self._gmail_oauth_settings.is_configured,
            )
        scopes = [item for item in (record.scopes or "").split() if item]
        return EmailConnectionView(
            status=record.status,
            gmail_address=record.gmail_address,
            scopes=scopes,
            last_synced_at=record.last_synced_at,
            last_error=record.last_error,
            oauth_configured=self._gmail_oauth_settings.is_configured,
        )

    async def get_connection_status(self, *, actor: ActorContext) -> EmailConnectionView:
        """Return the Owner's Gmail connection status without exposing encrypted tokens."""
        record = await self._repository.get_connection(owner_id=actor.user_id)
        return self._to_connection_view(record)

    async def start_oauth(self, *, actor: ActorContext) -> tuple[str, str]:
        """Generate PKCE + CSRF state cookie and return `(authorize_url, cookie_value)`."""
        if not self._gmail_oauth_settings.is_configured or not self._gmail_oauth_settings.client_id:
            raise GmailOAuthNotConfiguredError(
                "Gmail OAuth is not configured. Set GMAIL_OAUTH_CLIENT_ID and "
                "GMAIL_OAUTH_CLIENT_SECRET."
            )
        verifier = generate_pkce_verifier()
        challenge = compute_pkce_challenge(verifier)
        state = generate_oauth_state()

        authorize_url = build_gmail_authorize_url(
            auth_base_url=self._gmail_oauth_settings.auth_url,
            client_id=self._gmail_oauth_settings.client_id,
            redirect_uri=self._gmail_oauth_settings.redirect_uri,
            state=state,
            code_challenge=challenge,
        )
        cookie_value = self._state_codec.encode(
            state=state,
            code_verifier=verifier,
            owner_id=actor.user_id,
        )
        return authorize_url, cookie_value

    async def handle_oauth_callback(
        self,
        *,
        actor: ActorContext,
        code: str | None,
        state: str | None,
        error: str | None,
        cookie_value: str | None,
    ) -> EmailConnectionView:
        """Verify CSRF state + PKCE, exchange code for tokens, and persist encrypted tokens."""
        if error:
            raise GmailOAuthExchangeError(sanitize_oauth_error_message(error))

        code_verifier = self._state_codec.decode_and_verify(
            cookie_value=cookie_value,
            state=state,
            expected_owner_id=actor.user_id,
        )
        if not code or not code.strip():
            raise GmailOAuthExchangeError("Missing Gmail OAuth authorization code.")

        exchange = await self._oauth_client.exchange_code(
            code=code.strip(),
            code_verifier=code_verifier,
            redirect_uri=self._gmail_oauth_settings.redirect_uri,
        )

        # Preserve any prior refresh_token if Google omitted it during a reconnect flow.
        refresh_token = exchange.tokens.refresh_token
        if refresh_token is None:
            existing = await self._repository.get_connection(owner_id=actor.user_id)
            if existing is not None and existing.encrypted_tokens:
                try:
                    prior = _deserialize_token_bundle(
                        self._secret_box.decrypt_json(existing.encrypted_tokens)
                    )
                    refresh_token = prior.refresh_token
                except CredentialDecryptionError:
                    refresh_token = None

        bundle = OAuthTokenBundle(
            access_token=exchange.tokens.access_token,
            refresh_token=refresh_token,
            expires_at_iso=exchange.tokens.expires_at_iso,
            token_type=exchange.tokens.token_type,
            scope=exchange.tokens.scope,
        )
        encrypted_tokens = self._secret_box.encrypt_json(_serialize_token_bundle(bundle))

        saved = await self._repository.upsert_connection(
            owner_id=actor.user_id,
            gmail_address=exchange.gmail_address,
            status="connected",
            encrypted_tokens=encrypted_tokens,
            scopes=bundle.scope,
            last_error=None,
        )
        log_event(
            logger,
            logging.INFO,
            "gmail_oauth_connected",
            owner_id=str(actor.user_id),
            scopes=bundle.scope,
        )
        return self._to_connection_view(saved)

    async def _load_connection_bundle(self, *, owner_id: UUID) -> OAuthTokenBundle:
        record = await self._repository.get_connection(owner_id=owner_id)
        if record is None or record.status == "disconnected" or not record.encrypted_tokens:
            raise GmailNotConnectedError("Gmail account is not connected.")
        if record.status == "needs_reauth":
            raise GmailReauthRequiredError(
                record.last_error
                or "Gmail authorization expired or was revoked. Reconnect Gmail to resume sync."
            )
        try:
            return _deserialize_token_bundle(self._secret_box.decrypt_json(record.encrypted_tokens))
        except CredentialDecryptionError as exc:
            msg = "Stored Gmail credentials could not be decrypted. Reconnect Gmail."
            await self._repository.update_connection_status(
                owner_id=owner_id,
                status="needs_reauth",
                last_error=msg,
            )
            raise GmailReauthRequiredError(msg) from exc

    async def get_valid_access_token(
        self,
        *,
        actor: ActorContext,
        force_refresh: bool = False,
        failed_access_token: str | None = None,
    ) -> str:
        """Return a valid Gmail access token, refreshing or transitioning to `needs_reauth`."""
        bundle = await self._load_connection_bundle(owner_id=actor.user_id)
        if not force_refresh and _is_token_fresh(bundle.expires_at_iso):
            return bundle.access_token

        async with self._get_refresh_lock(actor.user_id):
            return await self._refresh_connection_tokens(
                actor=actor,
                force_refresh=force_refresh,
                failed_access_token=failed_access_token,
            )

    async def _refresh_connection_tokens(
        self,
        *,
        actor: ActorContext,
        force_refresh: bool,
        failed_access_token: str | None,
    ) -> str:
        # Re-read inside the per-owner lock so concurrent callers reuse newly refreshed tokens.
        bundle = await self._load_connection_bundle(owner_id=actor.user_id)
        if not force_refresh and _is_token_fresh(bundle.expires_at_iso):
            return bundle.access_token
        if (
            force_refresh
            and failed_access_token is not None
            and bundle.access_token != failed_access_token
            and _is_token_fresh(bundle.expires_at_iso)
        ):
            return bundle.access_token

        if not bundle.refresh_token:
            msg = "Gmail refresh token is missing. Reconnect Gmail to continue."
            await self._repository.update_connection_status(
                owner_id=actor.user_id,
                status="needs_reauth",
                last_error=msg,
            )
            raise GmailReauthRequiredError(msg)

        try:
            refreshed = await self._oauth_client.refresh_access_token(
                refresh_token=bundle.refresh_token
            )
        except GmailInvalidGrantError as exc:
            await self._repository.update_connection_status(
                owner_id=actor.user_id,
                status="needs_reauth",
                last_error=exc.detail,
            )
            log_event(
                logger,
                logging.WARNING,
                "gmail_oauth_needs_reauth",
                owner_id=str(actor.user_id),
                reason="invalid_grant",
            )
            raise GmailReauthRequiredError(exc.detail) from exc

        updated_bundle = OAuthTokenBundle(
            access_token=refreshed.access_token,
            refresh_token=refreshed.refresh_token or bundle.refresh_token,
            expires_at_iso=refreshed.expires_at_iso,
            token_type=bundle.token_type,
            scope=refreshed.scope or bundle.scope,
        )
        encrypted_tokens = self._secret_box.encrypt_json(_serialize_token_bundle(updated_bundle))
        await self._repository.update_connection_status(
            owner_id=actor.user_id,
            status="connected",
            last_error=None,
            encrypted_tokens=encrypted_tokens,
            update_tokens=True,
        )
        return updated_bundle.access_token

    async def disconnect(
        self,
        *,
        actor: ActorContext,
        purge_data: bool = False,
    ) -> EmailConnectionView:
        """Revoke/clear stored Gmail tokens and optionally purge local email data."""
        if self._drainer is not None:
            await self._drainer.stop_owner(actor.user_id)

        record = await self._repository.get_connection(owner_id=actor.user_id)
        if record is not None and record.encrypted_tokens:
            try:
                bundle = _deserialize_token_bundle(
                    self._secret_box.decrypt_json(record.encrypted_tokens)
                )
                token_to_revoke = bundle.refresh_token or bundle.access_token
                await self._oauth_client.revoke_token(token=token_to_revoke)
            except (CredentialDecryptionError, GmailOAuthExchangeError, httpx.HTTPError):
                log_event(
                    logger,
                    logging.WARNING,
                    "gmail_oauth_revoke_best_effort_failed",
                    owner_id=str(actor.user_id),
                )

        updated = await self._repository.disconnect_connection(
            owner_id=actor.user_id,
            purge_data=purge_data,
        )
        log_event(
            logger,
            logging.INFO,
            "gmail_oauth_disconnected",
            owner_id=str(actor.user_id),
            purge_data=purge_data,
        )
        return self._to_connection_view(updated)

    async def search_emails(
        self,
        *,
        actor: ActorContext,
        query: str,
        limit: int = 20,
    ) -> list[EmailSummaryRecord]:
        """Search synced emails owned by the verified `ActorContext`."""
        return await self._repository.search_emails(
            owner_id=actor.user_id,
            query=query,
            limit=limit,
        )

    async def get_email_thread(
        self,
        *,
        actor: ActorContext,
        thread_id: str,
        limit: int = 500,
    ) -> list[EmailSummaryRecord]:
        """Return ordered emails in a thread owned by the verified `ActorContext`."""
        return await self._repository.get_email_thread(
            owner_id=actor.user_id,
            thread_id=thread_id,
            limit=limit,
        )

    async def list_emails(
        self,
        *,
        actor: ActorContext,
        tray: EmailTrayFilter | None = None,
        topic: TopicName | None = None,
        include_handled: bool = False,
        handled_only: bool = False,
        query: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[EmailSummaryRecord], int]:
        """List synced emails owned by the verified `ActorContext` with Tray/Topic filters."""
        return await self._repository.list_emails(
            owner_id=actor.user_id,
            tray=tray,
            topic=topic,
            include_handled=include_handled,
            handled_only=handled_only,
            query=query,
            limit=limit,
            offset=offset,
        )

    async def set_email_read(
        self,
        *,
        actor: ActorContext,
        email_id: UUID,
        is_read: bool = True,
    ) -> EmailSummaryRecord:
        """Persist local `is_read` state for a verified Owner's Email."""
        updated = await self._repository.set_email_read(
            owner_id=actor.user_id,
            email_id=email_id,
            is_read=is_read,
        )
        if updated is None:
            raise EmailNotFoundError("Requested email was not found.")
        return updated

    async def record_feedback(
        self,
        *,
        actor: ActorContext,
        email_id: UUID,
        kind: FeedbackKind,
        value: str | None = None,
    ) -> EmailSummaryRecord:
        """Append a Tray correction or Handled/Unhandled feedback event for an Email."""
        updated = await self._repository.add_email_feedback(
            owner_id=actor.user_id,
            email_id=email_id,
            kind=kind,
            value=value,
            created_at=datetime.now(UTC),
        )
        if updated is None:
            raise EmailNotFoundError("Requested email was not found.")
        return updated

    async def mark_tray_handled(
        self,
        *,
        actor: ActorContext,
        tray: TrayName,
    ) -> tuple[UUID, ...]:
        """Mark all active Emails whose effective Tray matches `tray` as Handled."""
        return await self._repository.mark_tray_handled(
            owner_id=actor.user_id,
            tray=tray,
            created_at=datetime.now(UTC),
        )

    async def get_email_detail(
        self,
        *,
        actor: ActorContext,
        email_id: UUID,
    ) -> EmailSummaryRecord:
        """Return a single synced email owned by `ActorContext`, or raise 404."""
        record = await self._repository.get_email_by_id(
            owner_id=actor.user_id,
            email_id=email_id,
        )
        if record is None:
            raise EmailNotFoundError("Requested email was not found.")
        return record

    async def get_latest_sync_run(self, *, actor: ActorContext) -> EmailSyncRunRecord | None:
        """Return the latest Gmail sync run status for the verified Owner."""
        return await self._repository.get_latest_sync_run(owner_id=actor.user_id)

    async def start_triage(self, *, actor: ActorContext) -> EmailTriageStateRecord:
        """Kick the durable background Triage drainer for the verified Owner."""
        if self._drainer is None:
            raise ClassifierNotConfiguredError("Email triage drainer is not configured.")
        return await self._drainer.start(owner_id=actor.user_id, wake_if_sleeping=True)

    async def reset_triage(self, *, actor: ActorContext) -> EmailTriageResetRecord:
        """Stop active triage drainer and clear classifications/corrections while keeping emails."""
        if self._drainer is not None:
            await self._drainer.stop_owner(actor.user_id)
        result = await self._repository.reset_triage(owner_id=actor.user_id)
        log_event(
            logger,
            logging.INFO,
            "email_triage_reset",
            owner_id=str(actor.user_id),
            cleared_classifications=result.cleared_classifications,
            cleared_corrections=result.cleared_corrections,
            pending_emails=result.pending_emails,
        )
        return result

    async def get_stats(self, *, actor: ActorContext) -> EmailStatsRecord:
        """Return per-Tray counts, agreement %, token spend, and drainer state for Owner."""
        stats = await self._repository.get_email_stats(owner_id=actor.user_id)
        active_provider = self._drainer.active_provider if self._drainer is not None else None
        return replace(stats, active_provider=active_provider)

    async def sync_emails(
        self,
        *,
        actor: ActorContext,
        mode: EmailSyncMode = "initial",
        trigger_type: EmailSyncTriggerType | None = None,
        background: bool = False,
    ) -> EmailSyncExecutionResult:
        """Run or schedule a paced read-only Gmail sync under a per-owner run lock."""
        if self._gmail_client is None:
            raise GmailApiError("Gmail REST client is not configured.")

        resolved_trigger = trigger_type or _mode_to_trigger_type(mode)
        access_token = await self.get_valid_access_token(actor=actor)

        if background:
            return await self._start_background_sync(
                actor=actor,
                mode=mode,
                trigger_type=resolved_trigger,
                initial_access_token=access_token,
            )

        async with self._repository.sync_execution_lock(
            owner_id=actor.user_id,
            trigger_type=resolved_trigger,
            stale_after_seconds=600.0,
        ) as acquisition:
            if not acquisition.acquired:
                log_event(
                    logger,
                    logging.INFO,
                    "email_sync_skipped_already_running",
                    owner_id=str(actor.user_id),
                    trigger_type=resolved_trigger,
                    active_run_id=str(acquisition.run.id),
                )
                return EmailSyncExecutionResult(run=acquisition.run, already_running=True)

            completed_run = await self._execute_acquired_sync(
                actor=actor,
                mode=mode,
                run=acquisition.run,
                initial_access_token=access_token,
            )
            return EmailSyncExecutionResult(run=completed_run, already_running=False)

    async def _start_background_sync(
        self,
        *,
        actor: ActorContext,
        mode: EmailSyncMode,
        trigger_type: EmailSyncTriggerType,
        initial_access_token: str,
    ) -> EmailSyncExecutionResult:
        loop = asyncio.get_running_loop()
        ready_future: asyncio.Future[EmailSyncExecutionResult] = loop.create_future()

        async def _runner() -> None:
            try:
                async with self._repository.sync_execution_lock(
                    owner_id=actor.user_id,
                    trigger_type=trigger_type,
                    stale_after_seconds=600.0,
                ) as acquisition:
                    initial_result = EmailSyncExecutionResult(
                        run=acquisition.run,
                        already_running=not acquisition.acquired,
                    )
                    if not ready_future.done():
                        ready_future.set_result(initial_result)
                    if not acquisition.acquired:
                        return
                    await self._execute_acquired_sync(
                        actor=actor,
                        mode=mode,
                        run=acquisition.run,
                        initial_access_token=initial_access_token,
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
                    "email_background_sync_failed",
                    owner_id=str(actor.user_id),
                    error_type=type(exc).__name__,
                )

        task = asyncio.create_task(_runner(), name="omnibrief-background-email-sync")
        self._background_sync_tasks.add(task)
        task.add_done_callback(self._background_sync_tasks.discard)
        return await ready_future

    async def shutdown(self) -> None:
        """Cancel and await running background sync and triage drainer tasks on shutdown."""
        if self._drainer is not None:
            await self._drainer.shutdown()
        if not self._background_sync_tasks:
            return
        tasks = list(self._background_sync_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._background_sync_tasks.clear()

    async def _collect_inbox_message_ids(
        self,
        *,
        runner: _SyncGmailRunner,
        query: str,
        limit: int,
    ) -> list[str]:
        assert self._gmail_client is not None
        gmail_client = self._gmail_client
        collected: list[str] = []
        seen: set[str] = set()
        page_token: str | None = None

        while len(collected) < limit:
            remaining = limit - len(collected)
            current_page_token = page_token

            async def _fetch_page(
                tok: str,
                *,
                q: str = query,
                mr: int = remaining,
                pt: str | None = current_page_token,
            ) -> GmailMessageListPage:
                return await gmail_client.list_messages(
                    access_token=tok,
                    query=q,
                    max_results=mr,
                    page_token=pt,
                )

            page = await runner.call(_fetch_page)
            for msg_id in page.message_ids:
                if msg_id not in seen:
                    seen.add(msg_id)
                    collected.append(msg_id)
                if len(collected) >= limit:
                    break
            if not page.next_page_token or not page.message_ids:
                break
            page_token = page.next_page_token

        return collected

    async def _collect_history_message_ids(
        self,
        *,
        runner: _SyncGmailRunner,
        start_history_id: str,
    ) -> tuple[list[str], str | None]:
        assert self._gmail_client is not None
        gmail_client = self._gmail_client
        collected: list[str] = []
        seen: set[str] = set()
        latest_history_id: str | None = None
        page_token: str | None = None

        while True:
            current_page_token = page_token

            async def _fetch_history_page(
                tok: str,
                *,
                sh: str = start_history_id,
                pt: str | None = current_page_token,
            ) -> GmailHistoryPage:
                return await gmail_client.list_history(
                    access_token=tok,
                    start_history_id=sh,
                    page_token=pt,
                )

            page = await runner.call(_fetch_history_page)
            if page.latest_history_id:
                latest_history_id = page.latest_history_id
            for msg_id in page.added_message_ids:
                if msg_id not in seen:
                    seen.add(msg_id)
                    collected.append(msg_id)
            if not page.next_page_token:
                break
            page_token = page.next_page_token

        return collected, latest_history_id

    async def _execute_acquired_sync(
        self,
        *,
        actor: ActorContext,
        mode: EmailSyncMode,
        run: EmailSyncRunRecord,
        initial_access_token: str,
    ) -> EmailSyncRunRecord:
        assert self._gmail_client is not None
        gmail_client = self._gmail_client
        reset_fn = getattr(gmail_client, "reset_pacing", None)
        if callable(reset_fn):
            reset_fn()

        sync_limit = self._sync_config.sync_limit
        fetch_more_limit = self._sync_config.fetch_more_limit
        snippet_max_chars = self._sync_config.snippet_max_chars
        runner = _SyncGmailRunner(self, actor, initial_access_token)
        fetched_count = 0
        total_count = 0

        try:
            connection = await self._repository.get_connection(owner_id=actor.user_id)
            next_history_id: str | None = None
            profile_email: str | None = None

            if mode == "initial":
                profile = await runner.call(lambda tok: gmail_client.get_profile(access_token=tok))
                profile_email = profile.email_address
                next_history_id = profile.history_id
                message_ids = await self._collect_inbox_message_ids(
                    runner=runner,
                    query="in:inbox",
                    limit=sync_limit,
                )
            elif mode == "new":
                last_history_id = connection.last_history_id if connection is not None else None
                if last_history_id:
                    try:
                        message_ids, next_history_id = await self._collect_history_message_ids(
                            runner=runner,
                            start_history_id=last_history_id,
                        )
                    except GmailHistoryExpiredError:
                        log_event(
                            logger,
                            logging.WARNING,
                            "gmail_history_expired_fallback",
                            owner_id=str(actor.user_id),
                            stale_history_id=last_history_id,
                        )
                        profile = await runner.call(
                            lambda tok: gmail_client.get_profile(access_token=tok)
                        )
                        profile_email = profile.email_address
                        next_history_id = profile.history_id
                        message_ids = await self._collect_inbox_message_ids(
                            runner=runner,
                            query="in:inbox",
                            limit=sync_limit,
                        )
                else:
                    profile = await runner.call(
                        lambda tok: gmail_client.get_profile(access_token=tok)
                    )
                    profile_email = profile.email_address
                    next_history_id = profile.history_id
                    message_ids = await self._collect_inbox_message_ids(
                        runner=runner,
                        query="in:inbox",
                        limit=sync_limit,
                    )
            else:
                oldest = await self._repository.get_oldest_received_at(owner_id=actor.user_id)
                query = (
                    f"in:inbox before:{int(oldest.timestamp())}"
                    if oldest is not None
                    else "in:inbox"
                )
                message_ids = await self._collect_inbox_message_ids(
                    runner=runner,
                    query=query,
                    limit=fetch_more_limit,
                )
                if connection is not None and not connection.last_history_id:
                    profile = await runner.call(
                        lambda tok: gmail_client.get_profile(access_token=tok)
                    )
                    profile_email = profile.email_address
                    next_history_id = profile.history_id

            total_count = len(message_ids)
            await self._repository.update_sync_run_progress(
                run_id=run.id,
                owner_id=actor.user_id,
                phase="fetching",
                fetched_count=0,
                total_count=total_count,
            )

            for idx in range(0, total_count, _SYNC_BATCH_SIZE):
                batch_ids = message_ids[idx : idx + _SYNC_BATCH_SIZE]
                parsed_batch: list[ParsedGmailMessage] = []
                for msg_id in batch_ids:

                    async def _fetch_message(
                        tok: str,
                        *,
                        mid: str = msg_id,
                    ) -> dict[str, object]:
                        return await gmail_client.get_message(
                            access_token=tok,
                            message_id=mid,
                        )

                    raw_msg = await runner.call(_fetch_message)
                    parsed_batch.append(
                        parse_gmail_message(raw_msg, snippet_max_chars=snippet_max_chars)
                    )

                batch_threads = {item.thread_id for item in parsed_batch if item.thread_id}

                async def _fetch_sent(
                    tok: str,
                    *,
                    tids: set[str] = batch_threads,
                ) -> set[str]:
                    return await gmail_client.list_sent_thread_ids(
                        access_token=tok,
                        target_thread_ids=tids,
                    )

                sent_threads = await runner.call(_fetch_sent)

                synced_at = datetime.now(UTC)
                upsert_rows = [
                    UpsertEmailData(
                        gmail_message_id=item.gmail_message_id,
                        thread_id=item.thread_id,
                        from_name=item.from_name,
                        from_email=item.from_email,
                        from_domain=item.from_domain,
                        subject=item.subject,
                        snippet=item.snippet,
                        body_clean=item.body_clean,
                        received_at=item.received_at,
                        has_unsubscribe=item.has_unsubscribe,
                        is_reply_to_me=item.thread_id in sent_threads,
                        gmail_is_unread=item.gmail_is_unread,
                        synced_at=synced_at,
                    )
                    for item in parsed_batch
                ]
                await self._repository.upsert_emails(owner_id=actor.user_id, emails=upsert_rows)
                fetched_count += len(upsert_rows)
                await self._repository.update_sync_run_progress(
                    run_id=run.id,
                    owner_id=actor.user_id,
                    phase="fetching",
                    fetched_count=fetched_count,
                    total_count=total_count,
                )

            await self._repository.update_connection_sync_checkpoint(
                owner_id=actor.user_id,
                last_history_id=next_history_id,
                last_synced_at=datetime.now(UTC),
                gmail_address=profile_email,
            )
            completed = await self._repository.complete_sync_run(
                run_id=run.id,
                owner_id=actor.user_id,
                fetched_count=fetched_count,
                total_count=total_count,
            )
            log_event(
                logger,
                logging.INFO,
                "email_sync_completed",
                owner_id=str(actor.user_id),
                mode=mode,
                fetched_count=fetched_count,
                total_count=total_count,
            )
            if self._drainer is not None and self._drainer.is_enabled:
                pending = await self._repository.count_pending_triage_emails(owner_id=actor.user_id)
                if pending > 0:
                    await self._drainer.start(
                        owner_id=actor.user_id,
                        wake_if_sleeping=False,
                    )
            return completed
        except GmailReauthRequiredError as exc:
            await self._repository.fail_sync_run(
                run_id=run.id,
                owner_id=actor.user_id,
                error_summary=exc.detail,
                fetched_count=fetched_count,
                total_count=total_count,
            )
            raise
        except GmailApiError as exc:
            await self._repository.fail_sync_run(
                run_id=run.id,
                owner_id=actor.user_id,
                error_summary=exc.detail,
                fetched_count=fetched_count,
                total_count=total_count,
            )
            raise
        except Exception as exc:
            await self._repository.fail_sync_run(
                run_id=run.id,
                owner_id=actor.user_id,
                error_summary=f"Email sync failed ({type(exc).__name__}).",
                fetched_count=fetched_count,
                total_count=total_count,
            )
            raise


class _SyncGmailRunner:
    """Tracks and refreshes the active Gmail access token across paginated sync calls."""

    def __init__(self, service: EmailService, actor: ActorContext, access_token: str) -> None:
        self._service = service
        self._actor = actor
        self.access_token = access_token

    async def call(self, fn: Callable[[str], Awaitable[_T]]) -> _T:
        try:
            return await fn(self.access_token)
        except GmailUnauthorizedError:
            self.access_token = await self._service.get_valid_access_token(
                actor=self._actor,
                force_refresh=True,
                failed_access_token=self.access_token,
            )
            return await fn(self.access_token)


def _mode_to_trigger_type(mode: EmailSyncMode) -> EmailSyncTriggerType:
    if mode == "new":
        return "manual_new"
    if mode == "older":
        return "manual_older"
    return "manual_initial"
