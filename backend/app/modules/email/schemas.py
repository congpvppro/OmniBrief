"""Pydantic HTTP request and response DTOs for the `email` module."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from app.modules.email.domain import ConnectionStatus
from app.modules.email.service import EmailConnectionView


class EmailConnectionResponse(BaseModel):
    """Public Gmail connection status response omitting all OAuth token material."""

    status: ConnectionStatus
    gmail_address: str | None
    scopes: list[str]
    last_synced_at: datetime | None
    last_error: str | None
    oauth_configured: bool

    @classmethod
    def from_view(cls, view: EmailConnectionView) -> EmailConnectionResponse:
        return cls(
            status=view.status,
            gmail_address=view.gmail_address,
            scopes=list(view.scopes),
            last_synced_at=view.last_synced_at,
            last_error=view.last_error,
            oauth_configured=view.oauth_configured,
        )


class OAuthStartResponse(BaseModel):
    """Google OAuth consent redirect URL returned by `/api/v1/email/oauth/start`."""

    authorize_url: str


class DisconnectGmailRequest(BaseModel):
    """Disconnect payload keeping local data by default unless `purge_data=true`."""

    purge_data: bool = False
