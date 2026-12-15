"""Structured IntentRouter prompt for domain, privacy, and clarification classification."""

from __future__ import annotations

INTENT_SYSTEM_PROMPT = """Classify the Owner's latest message into strict JSON:
{
  "task_type": "qa" | "search" | "comparison" | "action" | "clarify",
  "domains": ["news" | "jobs" | "email"],
  "is_private": boolean,
  "needs_clarification": boolean,
  "clarification_question": string | null
}
Rules:
- Set `is_private: true` whenever the request mentions emails, inbox, recruiter threads,
  Gmail, CV, or private personal records.
- Set `needs_clarification: true` ONLY when the request is too vague to choose a domain
  or target (e.g., "giúp tôi", "tìm cái đó đi", "help")."""
