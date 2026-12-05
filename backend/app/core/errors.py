"""RFC 9457 Problem Details error contract and trace correlation middleware."""

from __future__ import annotations

import logging
import re
from uuid import uuid4

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app.core.logging import log_event

logger = logging.getLogger("omnibrief.errors")
_TRACE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class ProblemDetails(BaseModel):
    """RFC 9457 Problem Details payload with OmniBrief extensions."""

    type: str
    title: str
    status: int
    detail: str
    code: str
    trace_id: str


class AppError(Exception):
    """Base application error mapped deterministically to RFC 9457 responses."""

    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    title: str = "Internal server error"
    code: str = "INTERNAL_ERROR"
    problem_type: str = "https://omnibrief.local/problems/internal-error"

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class AuthenticationRequiredError(AppError):
    """Raised when a protected request lacks a valid verified ActorContext."""

    status_code = status.HTTP_401_UNAUTHORIZED
    title = "Authentication required"
    code = "AUTH_REQUIRED"
    problem_type = "https://omnibrief.local/problems/authentication-required"


class InvalidCredentialsError(AppError):
    """Raised when Owner Login credentials fail verification."""

    status_code = status.HTTP_401_UNAUTHORIZED
    title = "Invalid credentials"
    code = "INVALID_CREDENTIALS"
    problem_type = "https://omnibrief.local/problems/invalid-credentials"


class RateLimitExceededError(AppError):
    """Raised when repeated authentication attempts exceed the allowed threshold."""

    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    title = "Too many requests"
    code = "RATE_LIMITED"
    problem_type = "https://omnibrief.local/problems/rate-limited"


class DatabaseUnavailableError(AppError):
    """Raised when PostgreSQL or required extensions fail readiness checks."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    title = "Database unavailable"
    code = "DATABASE_UNAVAILABLE"
    problem_type = "https://omnibrief.local/problems/database-unavailable"


class LlmNotConfiguredError(AppError):
    """Raised when AI curation runs without an LLM API key configured."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    title = "LLM provider not configured"
    code = "LLM_NOT_CONFIGURED"
    problem_type = "https://omnibrief.local/problems/llm-not-configured"


class LlmUpstreamError(AppError):
    """Raised when the configured LLM provider fails or returns invalid structured output."""

    status_code = status.HTTP_502_BAD_GATEWAY
    title = "LLM upstream failure"
    code = "LLM_UPSTREAM_ERROR"
    problem_type = "https://omnibrief.local/problems/llm-upstream-error"


class LlmRateLimitError(LlmUpstreamError):
    """Raised when the configured LLM provider rejects a request with HTTP 429."""

    def __init__(self, detail: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(detail)
        self.retry_after_seconds = retry_after_seconds


class SyncTimeoutError(AppError):
    """Raised when a news ingestion sync exceeds its overall execution timeout."""

    status_code = status.HTTP_504_GATEWAY_TIMEOUT
    title = "News sync timed out"
    code = "SYNC_TIMEOUT"
    problem_type = "https://omnibrief.local/problems/sync-timeout"


class EmbeddingUpstreamError(AppError):
    """Raised when the configured embedding provider fails or returns invalid vectors."""

    status_code = status.HTTP_502_BAD_GATEWAY
    title = "Embedding upstream failure"
    code = "EMBEDDING_UPSTREAM_ERROR"
    problem_type = "https://omnibrief.local/problems/embedding-upstream-error"


def get_trace_id(request: Request) -> str:
    """Return the request correlation ID, generating one if missing."""
    trace_id = getattr(request.state, "trace_id", None)
    if isinstance(trace_id, str) and trace_id:
        return trace_id
    generated = uuid4().hex
    request.state.trace_id = generated
    return generated


class TraceIdMiddleware(BaseHTTPMiddleware):
    """Attach a correlation trace ID to each request state and response header."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = request.headers.get("X-Trace-Id", "")
        trace_id = incoming if _TRACE_ID_PATTERN.match(incoming) else uuid4().hex
        request.state.trace_id = trace_id
        response = await call_next(request)
        response.headers["X-Trace-Id"] = trace_id
        return response


def _problem_response(
    *,
    request: Request,
    status_code: int,
    title: str,
    detail: str,
    code: str,
    problem_type: str,
) -> JSONResponse:
    trace_id = get_trace_id(request)
    payload = ProblemDetails(
        type=problem_type,
        title=title,
        status=status_code,
        detail=detail,
        code=code,
        trace_id=trace_id,
    )
    return JSONResponse(
        status_code=status_code,
        content=payload.model_dump(),
        media_type="application/problem+json",
        headers={"X-Trace-Id": trace_id},
    )


def database_error_detail(exc: BaseException) -> str:
    """Return an actionable non-secret detail message for database outages or missing schemas."""
    if isinstance(exc, ProgrammingError):
        return "Database schema is not initialized. Run alembic upgrade head."
    return "Database is currently unavailable. Check PostgreSQL connectivity and APP_DATABASE_URL."


def register_exception_handlers(app: FastAPI) -> None:
    """Register centralized RFC 9457 exception handlers without leaking internals."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        log_event(
            logger,
            logging.WARNING,
            "http_app_error",
            trace_id=get_trace_id(request),
            code=exc.code,
            status_code=exc.status_code,
            path=request.url.path,
        )
        return _problem_response(
            request=request,
            status_code=exc.status_code,
            title=exc.title,
            detail=exc.detail,
            code=exc.code,
            problem_type=exc.problem_type,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        log_event(
            logger,
            logging.INFO,
            "http_validation_error",
            trace_id=get_trace_id(request),
            path=request.url.path,
            error_count=len(exc.errors()),
        )
        return _problem_response(
            request=request,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            title="Validation failed",
            detail="One or more request parameters failed validation.",
            code="VALIDATION_ERROR",
            problem_type="https://omnibrief.local/problems/validation-error",
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _problem_response(
            request=request,
            status_code=exc.status_code,
            title="HTTP error",
            detail=str(exc.detail),
            code=f"HTTP_{exc.status_code}",
            problem_type=f"https://omnibrief.local/problems/http-{exc.status_code}",
        )

    @app.exception_handler(SQLAlchemyError)
    async def handle_database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        trace_id = get_trace_id(request)
        log_event(
            logger,
            logging.ERROR,
            "http_database_error",
            trace_id=trace_id,
            path=request.url.path,
            error_type=type(exc).__name__,
        )
        detail = database_error_detail(exc)
        return _problem_response(
            request=request,
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            title=DatabaseUnavailableError.title,
            detail=detail,
            code=DatabaseUnavailableError.code,
            problem_type=DatabaseUnavailableError.problem_type,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        log_event(
            logger,
            logging.ERROR,
            "http_unhandled_error",
            trace_id=get_trace_id(request),
            path=request.url.path,
            error_type=type(exc).__name__,
        )
        return _problem_response(
            request=request,
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            title="Internal server error",
            detail="An unexpected error occurred while processing the request.",
            code="INTERNAL_ERROR",
            problem_type="https://omnibrief.local/problems/internal-error",
        )
