"""Sliding-window conversation memory with rolling summary compression."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class ConversationMemoryWindow:
    """Bounded conversation window keeping recent turns verbatim plus a rolling summary."""

    recent_messages: tuple[dict[str, str], ...]
    rolling_summary: str


def build_memory_window(
    *,
    messages: Sequence[dict[str, str]],
    existing_summary: str = "",
    max_recent_messages: int = 8,
    max_summary_chars: int = 1200,
) -> ConversationMemoryWindow:
    """Trim long conversations into a sliding window and update the rolling summary."""
    normalized = [
        {
            "role": str(msg.get("role", "user")).strip() or "user",
            "content": str(msg.get("content", "")).strip(),
        }
        for msg in messages
        if str(msg.get("content", "")).strip()
    ]
    if len(normalized) <= max_recent_messages:
        return ConversationMemoryWindow(
            recent_messages=tuple(normalized),
            rolling_summary=existing_summary.strip()[:max_summary_chars],
        )

    overflow = normalized[:-max_recent_messages]
    recent = normalized[-max_recent_messages:]
    summary_parts: list[str] = []
    if existing_summary.strip():
        summary_parts.append(existing_summary.strip())
    for item in overflow:
        snippet = item["content"].replace("\n", " ")[:160]
        summary_parts.append(f"[{item['role']}] {snippet}")

    combined = " | ".join(summary_parts)
    if len(combined) > max_summary_chars:
        combined = combined[-max_summary_chars:]
    return ConversationMemoryWindow(
        recent_messages=tuple(recent),
        rolling_summary=combined,
    )
