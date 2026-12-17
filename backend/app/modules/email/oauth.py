"""Gmail read-only OAuth 2.0 HTTP adapter and encrypted state/PKCE cookie codec."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx

from app.core.config import GmailOAuthSettings
from app.core.crypto import CredentialDecryptionError, SecretBox
from app.modules.email.domain import (
    GMAIL_COMPOSE_SCOPE,
    GMAIL_MODIFY_SCOPE,
    OAUTH_STATE_TTL_SECONDS,
    GmailOAuthScopeMode,
    is_invalid_grant_error,
    sanitize_oauth_error_message,
    validate_gmail_scopes,
)
from app.modules.email.errors import (
    GmailInvalidGrantError,
    GmailOAuthExchangeError,
    GmailOAuthNotConfiguredError,
    GmailOAuthScopeError,
    GmailOAuthStateError,
)
from app.modules.email.ports import OAuthExchangeResult, OAuthRefreshResult, OAuthTokenBundle


def _parse_oauth_error_payload(response: httpx.Response) -> tuple[str | None, str | None]:
    try:
        payload = response.json()
    except ValueError:
        return None, None
    if not isinstance(payload, dict):
        return None, None
    raw_error = payload.get("error")
    raw_desc = payload.get("error_description")
    error_code = raw_error if isinstance(raw_error, str) else None
    error_desc = raw_desc if isinstance(raw_desc, str) else None
    return error_code, error_desc


def _compute_expires_at_iso(expires_in: object) -> str | None:
    if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool) and expires_in > 0:
        return (datetime.now(UTC) + timedelta(seconds=float(expires_in))).isoformat()
    return None


class OAuthStateCookieCodec:
    """Encrypts and verifies short-lived OAuth CSRF state + PKCE verifier cookies."""

    def __init__(
        self,
        secret_box: SecretBox,
        *,
        ttl_seconds: int = OAUTH_STATE_TTL_SECONDS,
    ) -> None:
        self._secret_box = secret_box
        self._ttl_seconds = ttl_seconds

    def encode(
        self,
        *,
        state: str,
        code_verifier: str,
        owner_id: UUID,
        scope_mode: GmailOAuthScopeMode = "readonly",
    ) -> str:
        """Encrypt state, PKCE verifier, scope mode, and owner binding into a cookie."""
        expires_at = datetime.now(UTC) + timedelta(seconds=self._ttl_seconds)
        return self._secret_box.encrypt_json(
            {
                "state": state,
                "code_verifier": code_verifier,
                "owner_id": str(owner_id),
                "scope_mode": scope_mode,
                "exp": expires_at.isoformat(),
            }
        )

    def decode_and_verify_with_scope(
        self,
        *,
        cookie_value: str | None,
        state: str | None,
        expected_owner_id: UUID,
    ) -> tuple[str, GmailOAuthScopeMode]:
        """Validate CSRF state, expiry, and owner binding; return `(code_verifier, scope_mode)`."""
        if not cookie_value or not state:
            raise GmailOAuthStateError("Missing Gmail OAuth state or verification cookie.")
        try:
            payload = self._secret_box.decrypt_json(cookie_value)
        except CredentialDecryptionError as exc:
            raise GmailOAuthStateError("Gmail OAuth verification cookie is invalid.") from exc

        cookie_state = payload.get("state")
        code_verifier = payload.get("code_verifier")
        owner_raw = payload.get("owner_id")
        exp_raw = payload.get("exp")
        raw_scope_mode = payload.get("scope_mode", "readonly")

        if (
            not isinstance(cookie_state, str)
            or not isinstance(code_verifier, str)
            or not isinstance(owner_raw, str)
            or not isinstance(exp_raw, str)
        ):
            raise GmailOAuthStateError("Gmail OAuth verification cookie is malformed.")

        if not hmac.compare_digest(cookie_state, state):
            raise GmailOAuthStateError("Gmail OAuth state mismatch.")

        if owner_raw != str(expected_owner_id):
            raise GmailOAuthStateError("Gmail OAuth session does not match current Owner.")

        try:
            expires_at = datetime.fromisoformat(exp_raw)
        except ValueError as exc:
            raise GmailOAuthStateError("Gmail OAuth state timestamp is invalid.") from exc

        if expires_at <= datetime.now(UTC):
            raise GmailOAuthStateError("Gmail OAuth session expired. Please try again.")

        scope_mode: GmailOAuthScopeMode = "write" if raw_scope_mode == "write" else "readonly"
        return code_verifier, scope_mode

    def decode_and_verify(
        self,
        *,
        cookie_value: str | None,
        state: str | None,
        expected_owner_id: UUID,
    ) -> str:
        """Validate CSRF state, expiry, and owner binding; return PKCE `code_verifier`."""
        verifier, _ = self.decode_and_verify_with_scope(
            cookie_value=cookie_value,
            state=state,
            expected_owner_id=expected_owner_id,
        )
        return verifier


class HttpGmailOAuthClient:
    """Async `httpx` implementation of `GmailOAuthClient` (`IO-01`, `ADR-0003`)."""

    def __init__(self, *, settings: GmailOAuthSettings, http_client: httpx.AsyncClient) -> None:
        self._settings = settings
        self._http_client = http_client

    def _require_credentials(self) -> tuple[str, str]:
        if not self._settings.is_configured or self._settings.client_secret is None:
            raise GmailOAuthNotConfiguredError(
                "Gmail OAuth client credentials are not configured on the server."
            )
        assert self._settings.client_id is not None
        return self._settings.client_id, self._settings.client_secret.get_secret_value()

    async def exchange_code(
        self,
        *,
        code: str,
        code_verifier: str,
        redirect_uri: str,
        allow_write_scopes: bool = False,
    ) -> OAuthExchangeResult:
        """Exchange an authorization code + PKCE verifier for tokens and Gmail address."""
        client_id, client_secret = self._require_credentials()
        try:
            token_resp = await self._http_client.post(
                self._settings.token_url,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "code_verifier": code_verifier,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
                timeout=self._settings.timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise GmailOAuthExchangeError("Unable to reach Google OAuth token endpoint.") from exc

        if token_resp.status_code >= 400:
            err_code, err_desc = _parse_oauth_error_payload(token_resp)
            raise GmailOAuthExchangeError(sanitize_oauth_error_message(err_code, err_desc))

        try:
            token_json = token_resp.json()
        except ValueError as exc:
            raise GmailOAuthExchangeError("Google OAuth returned malformed token JSON.") from exc

        access_token = token_json.get("access_token") if isinstance(token_json, dict) else None
        if not isinstance(access_token, str) or not access_token:
            raise GmailOAuthExchangeError("Google OAuth response did not include an access token.")

        raw_refresh = token_json.get("refresh_token")
        refresh_token = raw_refresh if isinstance(raw_refresh, str) and raw_refresh else None
        raw_scope = token_json.get("scope")
        scope_str = raw_scope if isinstance(raw_scope, str) else None
        try:
            validated_scopes = validate_gmail_scopes(
                scope_str,
                allow_write=allow_write_scopes,
            )
        except ValueError as exc:
            raise GmailOAuthScopeError(str(exc)) from exc

        token_type = token_json.get("token_type")
        resolved_type = token_type if isinstance(token_type, str) and token_type else "Bearer"
        expires_at_iso = _compute_expires_at_iso(token_json.get("expires_in"))

        gmail_address = await self._fetch_gmail_address(access_token)
        return OAuthExchangeResult(
            tokens=OAuthTokenBundle(
                access_token=access_token,
                refresh_token=refresh_token,
                expires_at_iso=expires_at_iso,
                token_type=resolved_type,
                scope=" ".join(validated_scopes),
            ),
            gmail_address=gmail_address,
        )

    async def _fetch_gmail_address(self, access_token: str) -> str | None:
        try:
            profile_resp = await self._http_client.get(
                self._settings.userinfo_url,
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=self._settings.timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise GmailOAuthExchangeError(
                "Connected OAuth token could not verify Gmail profile."
            ) from exc

        if profile_resp.status_code >= 400:
            raise GmailOAuthExchangeError(
                "Google rejected the newly issued token when reading Gmail profile."
            )
        try:
            profile_json = profile_resp.json()
        except ValueError:
            return None
        email_addr = profile_json.get("emailAddress") if isinstance(profile_json, dict) else None
        return email_addr.strip().lower() if isinstance(email_addr, str) and email_addr else None

    async def refresh_access_token(self, *, refresh_token: str) -> OAuthRefreshResult:
        """Refresh an access token; raise `GmailInvalidGrantError` on `invalid_grant`."""
        client_id, client_secret = self._require_credentials()
        try:
            token_resp = await self._http_client.post(
                self._settings.token_url,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
                timeout=self._settings.timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise GmailOAuthExchangeError(
                "Unable to reach Google OAuth token refresh endpoint."
            ) from exc

        if token_resp.status_code >= 400:
            err_code, err_desc = _parse_oauth_error_payload(token_resp)
            if is_invalid_grant_error(err_code, err_desc):
                raise GmailInvalidGrantError(
                    sanitize_oauth_error_message("invalid_grant", err_desc)
                )
            raise GmailOAuthExchangeError(sanitize_oauth_error_message(err_code, err_desc))

        try:
            token_json = token_resp.json()
        except ValueError as exc:
            raise GmailOAuthExchangeError("Google OAuth refresh returned malformed JSON.") from exc

        access_token = token_json.get("access_token") if isinstance(token_json, dict) else None
        if not isinstance(access_token, str) or not access_token:
            raise GmailOAuthExchangeError("Google OAuth refresh did not return an access token.")

        raw_scope = token_json.get("scope")
        scope_str = raw_scope if isinstance(raw_scope, str) else None
        if scope_str:
            scope_tokens = {tok.strip() for tok in scope_str.split() if tok.strip()}
            is_write_token = bool(scope_tokens & {GMAIL_COMPOSE_SCOPE, GMAIL_MODIFY_SCOPE})
            try:
                validated_scopes = validate_gmail_scopes(
                    scope_str,
                    allow_write=is_write_token,
                )
                scope_str = " ".join(validated_scopes)
            except ValueError as exc:
                raise GmailOAuthScopeError(str(exc)) from exc

        raw_refresh = token_json.get("refresh_token")
        return OAuthRefreshResult(
            access_token=access_token,
            expires_at_iso=_compute_expires_at_iso(token_json.get("expires_in")),
            refresh_token=raw_refresh if isinstance(raw_refresh, str) and raw_refresh else None,
            scope=scope_str,
        )

    async def revoke_token(self, *, token: str) -> None:
        """Attempt best-effort OAuth token revocation with Google."""
        try:
            resp = await self._http_client.post(
                self._settings.revoke_url,
                data={"token": token},
                timeout=self._settings.timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise GmailOAuthExchangeError(
                "Failed to reach Google token revocation endpoint."
            ) from exc

        if resp.status_code >= 400:
            raise GmailOAuthExchangeError("Google token revocation returned an error status.")
