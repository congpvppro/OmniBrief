"""Composition root assembling process-scoped dependencies and FastAPI providers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from fastapi import Request

from app.core.auth import OwnerAuthService
from app.core.config import Settings
from app.infrastructure.database.session import DatabaseHealthChecker, DatabaseManager


@dataclass(frozen=True)
class AppContainer:
    """Process-level wired dependencies stored on `app.state.container`."""

    settings: Settings
    owner_auth: OwnerAuthService
    db_health: DatabaseHealthChecker
    db_manager: DatabaseManager | None = None


def build_container(
    *,
    settings: Settings,
    db_health: DatabaseHealthChecker | None = None,
) -> AppContainer:
    """Instantiate infrastructure adapters unless overridden for tests."""
    owner_auth = OwnerAuthService(settings)
    if db_health is not None:
        return AppContainer(
            settings=settings,
            owner_auth=owner_auth,
            db_health=db_health,
            db_manager=None,
        )

    db_manager = DatabaseManager(
        database_url=settings.database_url.get_secret_value(),
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        health_timeout_seconds=settings.database_health_timeout_seconds,
    )
    return AppContainer(
        settings=settings,
        owner_auth=owner_auth,
        db_health=db_manager,
        db_manager=db_manager,
    )


def get_settings(request: Request) -> Settings:
    """Resolve typed application settings from the process container."""
    return cast(AppContainer, request.app.state.container).settings


def get_owner_auth_service(request: Request) -> OwnerAuthService:
    """Resolve OwnerAuthService from the process container."""
    return cast(AppContainer, request.app.state.container).owner_auth


def get_db_health_checker(request: Request) -> DatabaseHealthChecker:
    """Resolve DatabaseHealthChecker from the process container."""
    return cast(AppContainer, request.app.state.container).db_health
