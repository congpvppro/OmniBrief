"""Application service owning Gmail OAuth lifecycle, connection state, and email reads."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from app.core.actor import ActorContext
from app.core.config import GmailOAuthSettings
from app.core.crypto import CredentialDecryptionError, SecretBox
from app.core.logging import log_event
from app.modules.email.domain import (
    ConnectionStatus,
    build_gmail_authorize_url,
    compute_pkce_challenge,
    generate_oauth_state,
    generate_pkce_verifier,
    sanitize_oauth_error_message,
)
from app.modules.email.errors import (
    GmailInvalidGrantError,
    GmailNotConnectedError,
    GmailOAuthExchangeError,
    GmailOAuthNotConfiguredError,
    GmailReauthRequiredError,
)
from app.modules.email.oauth import OAuthStateCookieCodec
from app.modules.email.ports import (
    EmailConnectionRecord,
    EmailRepository,
    EmailSummaryRecord,
    GmailOAuthClient,
    OAuthTokenBundle,
)

logger = logging.getLogger("omnibrief.email.service")
_TOKEN_REFRESH_SKEW = timedelta(seconds=60)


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
    ) -> None:
        self._repository = repository
        self._oauth_client = oauth_client
        self._gmail_oauth_settings = gmail_oauth_settings
        self._secret_box = secret_box
        self._state_codec = OAuthStateCookieCodec(secret_box)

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

    async def get_valid_access_token(self, *, actor: ActorContext) -> str:
        """Return a valid Gmail access token, refreshing or transitioning to `needs_reauth`."""
        record = await self._repository.get_connection(owner_id=actor.user_id)
        if record is None or record.status == "disconnected" or not record.encrypted_tokens:
            raise GmailNotConnectedError("Gmail account is not connected.")
        if record.status == "needs_reauth":
            raise GmailReauthRequiredError(
                record.last_error
                or "Gmail authorization expired or was revoked. Reconnect Gmail to resume sync."
            )

        try:
            bundle = _deserialize_token_bundle(
                self._secret_box.decrypt_json(record.encrypted_tokens)
            )
        except CredentialDecryptionError as exc:
            msg = "Stored Gmail credentials could not be decrypted. Reconnect Gmail."
            await self._repository.update_connection_status(
                owner_id=actor.user_id,
                status="needs_reauth",
                last_error=msg,
            )
            raise GmailReauthRequiredError(msg) from exc

        if _is_token_fresh(bundle.expires_at_iso):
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
    ) -> list[EmailSummaryRecord]:
        """Return ordered emails in a thread owned by the verified `ActorContext`."""
        return await self._repository.get_email_thread(
            owner_id=actor.user_id,
            thread_id=thread_id,
        )
