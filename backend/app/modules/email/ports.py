"""Domain ports and persistence/provider contracts owned by the `email` module."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.modules.email.domain import ConnectionStatus, TopicName, TrayName


@dataclass(frozen=True)
class OAuthTokenBundle:
    """Decrypted Gmail OAuth 2.0 token payload stored encrypted via `SecretBox`."""

    access_token: str
    refresh_token: str | None
    expires_at_iso: str | None
    token_type: str = "Bearer"
    scope: str = ""


@dataclass(frozen=True)
class OAuthExchangeResult:
    """Result of exchanging a Google OAuth authorization code with PKCE."""

    tokens: OAuthTokenBundle
    gmail_address: str | None


@dataclass(frozen=True)
class OAuthRefreshResult:
    """Result of refreshing an expired Gmail OAuth access token."""

    access_token: str
    expires_at_iso: str | None
    refresh_token: str | None = None
    scope: str | None = None


@dataclass(frozen=True)
class EmailConnectionRecord:
    """Persisted Gmail connection state scoped by `owner_id`."""

    id: UUID
    owner_id: UUID
    gmail_address: str | None
    status: ConnectionStatus
    encrypted_tokens: str | None
    scopes: str | None
    last_history_id: str | None
    last_synced_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class EmailSummaryRecord:
    """Read-only Email record with effective Tray/Handled state for cross-module readers."""

    id: UUID
    owner_id: UUID
    gmail_message_id: str
    thread_id: str
    from_name: str
    from_email: str
    from_domain: str
    subject: str
    snippet: str
    body_clean: str
    received_at: datetime
    is_read: bool
    tray: TrayName | None
    topic: TopicName | None
    urgency: int | None
    is_handled: bool


class GmailOAuthClient(Protocol):
    """Outbound OAuth 2.0 client port for Google token exchange, refresh, and revocation."""

    async def exchange_code(
        self,
        *,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> OAuthExchangeResult: ...

    async def refresh_access_token(self, *, refresh_token: str) -> OAuthRefreshResult: ...

    async def revoke_token(self, *, token: str) -> None: ...


class EmailRepository(Protocol):
    """Persistence port owning `email_*` tables scoped strictly by `owner_id`."""

    async def get_connection(self, *, owner_id: UUID) -> EmailConnectionRecord | None: ...

    async def upsert_connection(
        self,
        *,
        owner_id: UUID,
        gmail_address: str | None,
        status: ConnectionStatus,
        encrypted_tokens: str | None,
        scopes: str | None,
        last_error: str | None,
    ) -> EmailConnectionRecord: ...

    async def update_connection_status(
        self,
        *,
        owner_id: UUID,
        status: ConnectionStatus,
        last_error: str | None = None,
        encrypted_tokens: str | None = None,
        update_tokens: bool = False,
    ) -> EmailConnectionRecord | None: ...

    async def disconnect_connection(
        self,
        *,
        owner_id: UUID,
        purge_data: bool,
    ) -> EmailConnectionRecord | None: ...

    async def search_emails(
        self,
        *,
        owner_id: UUID,
        query: str,
        limit: int = 20,
    ) -> list[EmailSummaryRecord]: ...

    async def get_email_thread(
        self,
        *,
        owner_id: UUID,
        thread_id: str,
    ) -> list[EmailSummaryRecord]: ...
