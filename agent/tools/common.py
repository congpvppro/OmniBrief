"""Shared helpers for Wave 1 actor validation, UUID parsing, and sanitized tool outputs."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from agent.contracts.actor import AgentActor


def unauthorized_tool_json(message: str = "Valid authenticated ActorContext is required.") -> str:
    """Return a consistent JSON payload when a tool is called without a valid actor."""
    return json.dumps({"status": "unauthorized", "error_message": message}, ensure_ascii=False)


def error_tool_json(message: str) -> str:
    """Return a sanitized error JSON envelope without raw exception internals."""
    return json.dumps({"status": "error", "error_message": message}, ensure_ascii=False)


def parse_uuid_or_none(raw: str) -> UUID | None:
    """Parse a UUID string safely, returning None when malformed."""
    try:
        return UUID(raw.strip())
    except ValueError:
        return None


def check_actor_valid(actor: AgentActor) -> bool:
    """Validate that an injected actor carries a non-nil owner ID and email."""
    return actor.is_valid()


def to_evidence_dict(
    *,
    domain: str,
    source_id: str,
    title: str,
    locator: str,
    content_hash: str,
    canonical_url: str | None,
    score: float,
    excerpt: str,
    published_at: str | None = None,
) -> dict[str, Any]:
    """Serialize a normalized EvidenceReference payload for tool outputs."""
    return {
        "domain": domain,
        "source_id": source_id,
        "title": title,
        "locator": locator,
        "content_hash": content_hash,
        "canonical_url": canonical_url,
        "score": round(score, 6),
        "excerpt": excerpt,
        "published_at": published_at,
    }
