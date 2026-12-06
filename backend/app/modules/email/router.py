"""Authenticated HTTP endpoints for Gmail OAuth connection lifecycle."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse

from app.bootstrap import get_email_service, get_gmail_oauth_settings, get_settings
from app.core.actor import ActorContext
from app.core.auth import get_verified_actor
from app.core.config import GmailOAuthSettings, Settings
from app.modules.email.domain import OAUTH_COOKIE_NAME, OAUTH_STATE_TTL_SECONDS
from app.modules.email.schemas import (
    DisconnectGmailRequest,
    EmailConnectionResponse,
    EmailDetailResponse,
    EmailItemResponse,
    EmailListResponse,
    EmailStatsResponse,
    EmailSyncRunEnvelope,
    EmailSyncRunResponse,
    EmailSyncTriggerRequest,
    EmailTriageStateResponse,
    LatestEmailSyncRunEnvelope,
    OAuthStartResponse,
)
from app.modules.email.service import EmailService

router = APIRouter(prefix="/email", tags=["email"])


@router.get("/connection", response_model=EmailConnectionResponse)
async def get_email_connection(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
) -> EmailConnectionResponse:
    """Return the Owner's current Gmail connection state."""
    view = await service.get_connection_status(actor=actor)
    return EmailConnectionResponse.from_view(view)


@router.post("/oauth/start", response_model=OAuthStartResponse)
async def start_gmail_oauth(
    response: Response,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> OAuthStartResponse:
    """Start read-only Gmail OAuth 2.0 flow with PKCE and encrypted HttpOnly CSRF cookie."""
    authorize_url, cookie_value = await service.start_oauth(actor=actor)
    response.set_cookie(
        key=OAUTH_COOKIE_NAME,
        value=cookie_value,
        max_age=OAUTH_STATE_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=settings.effective_cookie_secure,
        path="/",
    )
    return OAuthStartResponse(authorize_url=authorize_url)


@router.get("/oauth/callback", response_model=EmailConnectionResponse)
async def handle_gmail_oauth_callback(
    request: Request,
    response: Response,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
    gmail_oauth_settings: Annotated[GmailOAuthSettings, Depends(get_gmail_oauth_settings)],
    settings: Annotated[Settings, Depends(get_settings)],
    code: Annotated[str | None, Query()] = None,
    state: Annotated[str | None, Query()] = None,
    error: Annotated[str | None, Query()] = None,
    format_param: Annotated[str | None, Query(alias="format")] = None,
) -> EmailConnectionResponse | RedirectResponse:
    """Handle Google OAuth callback, persist encrypted tokens, and return JSON or 302."""
    cookie_value = request.cookies.get(OAUTH_COOKIE_NAME)
    view = await service.handle_oauth_callback(
        actor=actor,
        code=code,
        state=state,
        error=error,
        cookie_value=cookie_value,
    )

    accept_header = request.headers.get("accept", "").lower()
    wants_json = format_param == "json" or "application/json" in accept_header
    if wants_json:
        response.delete_cookie(
            key=OAUTH_COOKIE_NAME,
            path="/",
            httponly=True,
            samesite="lax",
            secure=settings.effective_cookie_secure,
        )
        return EmailConnectionResponse.from_view(view)

    redirect = RedirectResponse(
        url=gmail_oauth_settings.frontend_redirect_url,
        status_code=status.HTTP_302_FOUND,
    )
    redirect.delete_cookie(
        key=OAUTH_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.effective_cookie_secure,
    )
    return redirect


@router.post("/disconnect", response_model=EmailConnectionResponse)
async def disconnect_gmail(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
    payload: Annotated[DisconnectGmailRequest | None, Body()] = None,
) -> EmailConnectionResponse:
    """Disconnect Gmail, clearing stored tokens while keeping local data by default."""
    purge_data = payload.purge_data if payload is not None else False
    view = await service.disconnect(actor=actor, purge_data=purge_data)
    return EmailConnectionResponse.from_view(view)


@router.post("/sync", response_model=EmailSyncRunEnvelope)
async def trigger_email_sync(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
    payload: Annotated[EmailSyncTriggerRequest | None, Body()] = None,
    background: Annotated[bool, Query()] = False,
) -> EmailSyncRunEnvelope:
    """Trigger immediate or background read-only Gmail sync (`initial`, `new`, or `older`)."""
    mode = payload.mode if payload is not None else "initial"
    run_background = background or (payload is not None and payload.background)
    result = await service.sync_emails(actor=actor, mode=mode, background=run_background)
    return EmailSyncRunEnvelope(
        run=EmailSyncRunResponse.from_record(result.run),
        already_running=result.already_running,
    )


@router.get("/sync/latest", response_model=LatestEmailSyncRunEnvelope)
async def get_latest_email_sync(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
) -> LatestEmailSyncRunEnvelope:
    """Return the Owner's most recent Gmail sync run status."""
    run = await service.get_latest_sync_run(actor=actor)
    return LatestEmailSyncRunEnvelope(
        run=EmailSyncRunResponse.from_record(run) if run is not None else None
    )


@router.get("/emails", response_model=EmailListResponse)
async def list_emails(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> EmailListResponse:
    """List synced Emails for the verified Owner ordered newest first."""
    records, total = await service.list_emails(
        actor=actor,
        query=q,
        limit=limit,
        offset=offset,
    )
    return EmailListResponse(
        emails=[EmailItemResponse.from_record(item) for item in records],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/emails/{email_id}", response_model=EmailDetailResponse)
async def get_email_detail(
    email_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
) -> EmailDetailResponse:
    """Return sanitized plain-text Email detail scoped strictly to the verified Owner."""
    record = await service.get_email_detail(actor=actor, email_id=email_id)
    return EmailDetailResponse.from_detail_record(record)


@router.post("/triage/start", response_model=EmailTriageStateResponse)
async def start_email_triage(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
) -> EmailTriageStateResponse:
    """Start or wake the background Email Triage drainer for the verified Owner."""
    state = await service.start_triage(actor=actor)
    return EmailTriageStateResponse.from_record(state)


@router.get("/stats", response_model=EmailStatsResponse)
async def get_email_stats(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
) -> EmailStatsResponse:
    """Return per-Tray counts, agreement %, estimated spend, and drainer status."""
    stats = await service.get_stats(actor=actor)
    return EmailStatsResponse.from_record(stats)
