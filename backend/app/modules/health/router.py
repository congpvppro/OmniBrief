"""HTTP router for liveness and readiness probes."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.bootstrap import get_db_health_checker
from app.core.errors import DatabaseUnavailableError, get_trace_id
from app.core.logging import log_event
from app.infrastructure.database.session import DatabaseHealthChecker
from app.modules.health.schemas import LiveHealthResponse, ReadyHealthResponse

logger = logging.getLogger("omnibrief.health")
router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live", response_model=LiveHealthResponse)
async def get_liveness() -> LiveHealthResponse:
    """Confirm the FastAPI process is alive."""
    return LiveHealthResponse(status="ok", service="omnibrief-api")


@router.get("/ready", response_model=ReadyHealthResponse)
async def get_readiness(
    request: Request,
    checker: Annotated[DatabaseHealthChecker, Depends(get_db_health_checker)],
) -> ReadyHealthResponse:
    """Verify database connectivity and pgvector extension readiness."""
    trace_id = get_trace_id(request)
    try:
        health = await checker.check()
    except Exception as exc:
        log_event(
            logger,
            logging.ERROR,
            "health_ready_failed",
            trace_id=trace_id,
            error_type=type(exc).__name__,
        )
        raise DatabaseUnavailableError("Database readiness check failed.") from exc

    if not health.ok:
        log_event(
            logger,
            logging.WARNING,
            "health_ready_unhealthy",
            trace_id=trace_id,
            reason="database_not_ok",
        )
        raise DatabaseUnavailableError("Database readiness check failed.")
    if not health.pgvector_enabled:
        log_event(
            logger,
            logging.WARNING,
            "health_ready_unhealthy",
            trace_id=trace_id,
            reason="pgvector_missing",
        )
        raise DatabaseUnavailableError("Required pgvector extension is not enabled.")

    return ReadyHealthResponse(status="ready", database="ok", pgvector=True)
