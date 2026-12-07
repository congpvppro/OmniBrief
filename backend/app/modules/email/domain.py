"""Framework-free domain constants and OAuth PKCE/scope invariants for the `email` module."""

from __future__ import annotations

import base64
import hashlib
import secrets
from collections.abc import Mapping
from typing import Literal, cast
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
EmailTrayFilter = Literal[
    "needs_reply", "updates", "promotional", "sales", "spam", "pending", "all"
]
TopicName = Literal["career", "school", "finance", "general"]
TriageProviderName = Literal["jev", "llm"]
FeedbackKind = Literal["corrected_tray", "handled", "unhandled"]
EmailSyncMode = Literal["initial", "new", "older"]
EmailSyncTriggerType = Literal["manual_initial", "manual_new", "manual_older", "scheduled"]
EmailSyncStatus = Literal["running", "completed", "failed"]
EmailSyncPhase = Literal["listing", "fetching", "done"]

OAUTH_COOKIE_NAME = "omnibrief_gmail_oauth"
OAUTH_STATE_TTL_SECONDS = 600
LOW_CONFIDENCE_MARGIN = 0.15
JEV_INPUT_COST_PER_MILLION_USD = 0.042
LLM_INPUT_COST_PER_MILLION_USD = 0.59


def normalize_tray_probs(
    raw_probs: Mapping[str, float] | None,
    *,
    selected_tray: TrayName,
) -> dict[str, float]:
    """Return a normalized 5-Tray probability map bounded to [0.0, 1.0]."""
    if not raw_probs:
        return {tray: (1.0 if tray == selected_tray else 0.0) for tray in TRAYS}
    cleaned: dict[str, float] = {}
    for tray in TRAYS:
        val = raw_probs.get(tray, 0.0)
        try:
            numeric = float(val)
        except (TypeError, ValueError):
            numeric = 0.0
        cleaned[tray] = max(0.0, min(1.0, numeric))
    total = sum(cleaned.values())
    if total <= 0.0:
        return {tray: (1.0 if tray == selected_tray else 0.0) for tray in TRAYS}
    return {tray: round(cleaned[tray] / total, 6) for tray in TRAYS}


def compute_low_confidence(tray_probs: Mapping[str, float]) -> bool:
    """Return True when top-1 minus top-2 Tray probability margin is below 0.15."""
    ordered = sorted(
        (max(0.0, float(v)) for v in tray_probs.values()),
        reverse=True,
    )
    if len(ordered) < 2:
        return False
    return (ordered[0] - ordered[1]) < LOW_CONFIDENCE_MARGIN


def pick_top_tray(tray_probs: Mapping[str, float], fallback: TrayName = "updates") -> TrayName:
    """Return the highest-probability Tray from a probability mapping."""
    best_tray: str = fallback
    best_score = -1.0
    for tray in TRAYS:
        score = float(tray_probs.get(tray, 0.0))
        if score > best_score:
            best_score = score
            best_tray = tray
    return cast(TrayName, best_tray)


def compute_agreement_ratio(*, classified: int, corrected: int) -> float | None:
    """Compute Owner-classifier agreement ratio in [0.0, 1.0], or None if unclassified."""
    if classified <= 0:
        return None
    agreed = max(0, classified - max(0, corrected))
    return round(agreed / classified, 4)


def estimate_triage_cost_usd(*, jev_input_tokens: int, llm_input_tokens: int = 0) -> float:
    """Estimate triage token spend in USD using Jev ($0.042/1M) and LLM input rates."""
    jev_cost = (max(0, jev_input_tokens) / 1_000_000.0) * JEV_INPUT_COST_PER_MILLION_USD
    llm_cost = (max(0, llm_input_tokens) / 1_000_000.0) * LLM_INPUT_COST_PER_MILLION_USD
    return round(jev_cost + llm_cost, 6)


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
