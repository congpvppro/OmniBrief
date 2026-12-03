"""FastAPI application factory and lifespan management."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.bootstrap import build_container
from app.core.config import Settings
from app.core.errors import TraceIdMiddleware, register_exception_handlers
from app.core.logging import configure_logging
from app.infrastructure.database.session import DatabaseHealthChecker
from app.modules.auth.router import router as auth_router
from app.modules.health.router import router as health_router


def create_app(
    *,
    settings: Settings | None = None,
    db_health: DatabaseHealthChecker | None = None,
) -> FastAPI:
    """Create and configure the OmniBrief FastAPI application."""
    configure_logging()
    resolved_settings = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        container = build_container(settings=resolved_settings, db_health=db_health)
        app.state.container = container
        try:
            yield
        finally:
            if container.db_manager is not None:
                await container.db_manager.dispose()

    app = FastAPI(
        title="OmniBrief API",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.add_middleware(TraceIdMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.parsed_cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Trace-Id"],
    )
    register_exception_handlers(app)

    api_v1 = APIRouter(prefix="/api/v1")
    api_v1.include_router(health_router)
    api_v1.include_router(auth_router)
    app.include_router(api_v1)
    return app
