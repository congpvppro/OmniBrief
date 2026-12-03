"""Trusted identity context derived exclusively from verified backend credentials."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID


@dataclass(frozen=True)
class ActorContext:
    """Verified actor propagated across routers, services, and persistence boundaries."""

    user_id: UUID
    email: str
    auth_mode: Literal["cookie", "dev_auto_login"]
    tenant_id: UUID | None = None
