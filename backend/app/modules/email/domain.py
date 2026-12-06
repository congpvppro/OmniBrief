"""Framework-free domain constants and OAuth PKCE/scope invariants for the `email` module."""

from __future__ import annotations

import base64
import hashlib
import secrets
from typing import Literal
from urllib.parse import urlencode

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
_DISALLOWED_GMAIL_WRITE_SCOPES = frozenset(
    {
        "https://www.googleapis.com/auth/gmail.modify",
        "https://www.googleapis.com/auth/gmail.compose",
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/gmail.insert",
        "https://www.googleapis.com/auth/gmail.labels",
        "https://mail.google.com/",
    }
)

TRAYS: tuple[str, ...] = ("needs_reply", "updates", "promotional", "sales", "spam")
TOPICS: tuple[str, ...] = ("career", "school", "finance", "general")

ConnectionStatus = Literal["connected", "needs_reauth", "disconnected"]
TrayName = Literal["needs_reply", "updates", "promotional", "sales", "spam"]
TopicName = Literal["career", "school", "finance", "general"]
TriageProviderName = Literal["jev", "llm"]
FeedbackKind = Literal["corrected_tray", "handled", "unhandled"]
EmailSyncMode = Literal["initial", "new", "older"]
EmailSyncTriggerType = Literal["manual_initial", "manual_new", "manual_older", "scheduled"]
EmailSyncStatus = Literal["running", "completed", "failed"]
EmailSyncPhase = Literal["listing", "fetching", "done"]

OAUTH_COOKIE_NAME = "omnibrief_gmail_oauth"
OAUTH_STATE_TTL_SECONDS = 600


def generate_pkce_verifier() -> str:
    """Return a high-entropy URL-safe PKCE code_verifier (RFC 7636)."""
    return secrets.token_urlsafe(48)


def compute_pkce_challenge(verifier: str) -> str:
    """Compute the S256 PKCE code_challenge without base64 padding."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def generate_oauth_state() -> str:
    """Generate a cryptographically random CSRF state token."""
    return secrets.token_urlsafe(32)


def build_gmail_authorize_url(
    *,
    auth_base_url: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
) -> str:
    """Build the Google OAuth 2.0 consent URL requesting strictly `gmail.readonly`."""
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": GMAIL_READONLY_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "false",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    separator = "&" if "?" in auth_base_url else "?"
    return f"{auth_base_url}{separator}{urlencode(params)}"


def validate_gmail_scopes(granted_scope_str: str | None) -> list[str]:
    """Ensure granted OAuth scopes include `gmail.readonly` and exclude Gmail write scopes."""
    if granted_scope_str is None or not granted_scope_str.strip():
        return [GMAIL_READONLY_SCOPE]

    scopes = [scope.strip() for scope in granted_scope_str.split() if scope.strip()]
    for scope in scopes:
        if scope in _DISALLOWED_GMAIL_WRITE_SCOPES:
            raise ValueError("Gmail OAuth token must remain strictly read-only in Phase 2.")

    if GMAIL_READONLY_SCOPE not in scopes:
        raise ValueError("Gmail OAuth token is missing required gmail.readonly scope.")

    return scopes


def is_invalid_grant_error(error_code: str | None, description: str | None = None) -> bool:
    """Return True when Google OAuth reports expired or revoked refresh authorization."""
    if error_code and error_code.strip().lower() == "invalid_grant":
        return True
    if description and "invalid_grant" in description.lower():
        return True
    return False


def sanitize_oauth_error_message(error_code: str | None, description: str | None = None) -> str:
    """Translate OAuth failure payloads into safe, non-secret status messages."""
    if is_invalid_grant_error(error_code, description):
        return (
            "Gmail authorization expired or was revoked. Reconnect Gmail to resume background sync."
        )
    if error_code and error_code.strip().lower() == "access_denied":
        return "Gmail authorization was cancelled before granting read-only access."
    return "Gmail authorization failed. Try reconnecting your Gmail account."
