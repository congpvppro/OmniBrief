"""Request and response schemas for Owner authentication."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class LoginRequest(BaseModel):
    """Owner credentials submitted on `/api/v1/auth/login`."""

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=512)


class OwnerSessionResponse(BaseModel):
    """Public representation of the authenticated Owner ActorContext."""

    user_id: UUID
    email: str
    auth_mode: Literal["cookie", "dev_auto_login"]


class LogoutResponse(BaseModel):
    """Confirmation payload after clearing the Owner session cookie."""

    status: Literal["logged_out"] = "logged_out"
