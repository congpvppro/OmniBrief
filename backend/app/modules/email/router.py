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
from app.modules.email.domain import (
    OAUTH_COOKIE_NAME,
    OAUTH_STATE_TTL_SECONDS,
    EmailTrayFilter,
    TopicName,
    TrayName,
)
from app.modules.email.schemas import (
    DisconnectGmailRequest,
    EmailConnectionResponse,
    EmailDetailResponse,
    EmailFeedbackRequest,
    EmailItemResponse,
    EmailListResponse,
    EmailReadRequest,
    EmailStatsResponse,
    EmailSyncRunEnvelope,
    EmailSyncRunResponse,
    EmailSyncTriggerRequest,
    EmailTriageResetResponse,
    EmailTriageStateResponse,
    LatestEmailSyncRunEnvelope,
    MarkTrayHandledResponse,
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
    tray: Annotated[EmailTrayFilter | None, Query()] = None,
    topic: Annotated[TopicName | None, Query()] = None,
    include_handled: Annotated[bool, Query()] = False,
    handled_only: Annotated[bool, Query()] = False,
    q: Annotated[str | None, Query(max_length=200)] = None,
    query: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> EmailListResponse:
    """List synced Emails for the verified Owner with Tray/Topic filters and urgency ordering."""
    resolved_query = query if query is not None else q
    records, total = await service.list_emails(
        actor=actor,
        tray=tray,
        topic=topic,
        include_handled=include_handled,
        handled_only=handled_only,
        query=resolved_query,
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


@router.post("/emails/{email_id}/read", response_model=EmailItemResponse)
async def mark_email_read(
    email_id: UUID,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
    payload: Annotated[EmailReadRequest | None, Body()] = None,
) -> EmailItemResponse:
    """Persist local PostgreSQL `is_read` state for the verified Owner's Email."""
    is_read = payload.is_read if payload is not None else True
    record = await service.set_email_read(actor=actor, email_id=email_id, is_read=is_read)
    return EmailItemResponse.from_record(record)


@router.post("/emails/{email_id}/feedback", response_model=EmailItemResponse)
async def post_email_feedback(
    email_id: UUID,
    payload: EmailFeedbackRequest,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
) -> EmailItemResponse:
    """Append an Owner Tray correction or Handled/Unhandled feedback event."""
    record = await service.record_feedback(
        actor=actor,
        email_id=email_id,
        kind=payload.kind,
        value=payload.value,
    )
    return EmailItemResponse.from_record(record)


@router.post("/trays/{tray}/mark-all-handled", response_model=MarkTrayHandledResponse)
async def mark_all_tray_handled(
    tray: TrayName,
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
) -> MarkTrayHandledResponse:
    """Mark all active Emails whose effective Tray matches `tray` as Handled."""
    email_ids = await service.mark_tray_handled(actor=actor, tray=tray)
    return MarkTrayHandledResponse(tray=tray, count=len(email_ids), email_ids=list(email_ids))


@router.post("/triage/start", response_model=EmailTriageStateResponse)
async def start_email_triage(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
) -> EmailTriageStateResponse:
    """Start or wake the background Email Triage drainer for the verified Owner."""
    state = await service.start_triage(actor=actor)
    return EmailTriageStateResponse.from_record(state)


@router.post("/triage/reset", response_model=EmailTriageResetResponse)
async def reset_email_triage(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
) -> EmailTriageResetResponse:
    """Clear Triage results and corrections while preserving synced Emails and connection."""
    result = await service.reset_triage(actor=actor)
    return EmailTriageResetResponse.from_record(result)


@router.get("/stats", response_model=EmailStatsResponse)
async def get_email_stats(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
    service: Annotated[EmailService, Depends(get_email_service)],
) -> EmailStatsResponse:
    """Return per-Tray counts, agreement %, estimated spend, and drainer status."""
    stats = await service.get_stats(actor=actor)
    return EmailStatsResponse.from_record(stats)
