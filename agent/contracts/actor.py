"""Verified actor contract injected into `agent/` entrypoints and tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

_NIL_UUID = UUID("00000000-0000-0000-0000-000000000000")


@dataclass(frozen=True)
class AgentActor:
    """Verified Owner identity propagated across RAG queries and Assistant tools."""

    user_id: UUID
    email: str
    auth_mode: Literal["cookie", "dev_auto_login"] = "cookie"
    tenant_id: UUID | None = None

    def is_valid(self) -> bool:
        """Return True when the actor carries a non-nil user_id and plausible email."""
        cleaned_email = self.email.strip()
        return self.user_id != _NIL_UUID and bool(cleaned_email) and "@" in cleaned_email
