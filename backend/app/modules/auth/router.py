"""HTTP router for Owner login, logout, and current session inspection."""

from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response

from app.bootstrap import get_owner_auth_service, get_settings
from app.core.actor import ActorContext
from app.core.auth import OwnerAuthService, get_verified_actor
from app.core.config import Settings
from app.core.errors import AppError, get_trace_id
from app.core.logging import log_event
from app.modules.auth.schemas import LoginRequest, LogoutResponse, OwnerSessionResponse

logger = logging.getLogger("omnibrief.auth")
router = APIRouter(prefix="/auth", tags=["auth"])


def _cookie_settings(settings: Settings) -> dict[str, object]:
    return {
        "key": settings.session_cookie_name,
        "path": "/",
        "httponly": True,
        "samesite": "lax",
        "secure": settings.effective_cookie_secure,
    }


def _client_key(request: Request) -> str:
    forwarded_for = request.headers.get("x-forwarded-for", "")
    if forwarded_for:
        first_hop = forwarded_for.split(",", 1)[0].strip()
        if first_hop:
            return first_hop
    return request.client.host if request.client is not None else "unknown"


@router.post("/login", response_model=OwnerSessionResponse)
async def login_owner(
    payload: LoginRequest,
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
    auth_service: Annotated[OwnerAuthService, Depends(get_owner_auth_service)],
) -> OwnerSessionResponse:
    """Authenticate configured Owner credentials and set a signed HttpOnly session cookie."""
    trace_id = get_trace_id(request)
    client_key = _client_key(request)
    try:
        actor, token = auth_service.authenticate(
            email=payload.email,
            password=payload.password,
            client_key=client_key,
        )
    except AppError as exc:
        log_event(
            logger,
            logging.WARNING,
            "auth_login_failed",
            trace_id=trace_id,
            code=exc.code,
            client_host=client_key,
        )
        raise

    cookie_samesite: Literal["lax"] = "lax"
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        samesite=cookie_samesite,
        secure=settings.effective_cookie_secure,
        path="/",
    )
    log_event(
        logger,
        logging.INFO,
        "auth_login_succeeded",
        trace_id=trace_id,
        user_id=str(actor.user_id),
        auth_mode=actor.auth_mode,
    )
    return OwnerSessionResponse(
        user_id=actor.user_id,
        email=actor.email,
        auth_mode=actor.auth_mode,
    )


@router.post("/logout", response_model=LogoutResponse)
async def logout_owner(
    request: Request,
    response: Response,
    settings: Annotated[Settings, Depends(get_settings)],
) -> LogoutResponse:
    """Clear the Owner session cookie."""
    cookie_params = _cookie_settings(settings)
    response.delete_cookie(
        key=str(cookie_params["key"]),
        path=str(cookie_params["path"]),
        httponly=bool(cookie_params["httponly"]),
        samesite="lax",
        secure=bool(cookie_params["secure"]),
    )
    log_event(logger, logging.INFO, "auth_logout", trace_id=get_trace_id(request))
    return LogoutResponse()


@router.get("/me", response_model=OwnerSessionResponse)
async def get_current_owner(
    actor: Annotated[ActorContext, Depends(get_verified_actor)],
) -> OwnerSessionResponse:
    """Return the verified ActorContext for the current session."""
    return OwnerSessionResponse(
        user_id=actor.user_id,
        email=actor.email,
        auth_mode=actor.auth_mode,
    )
