"""Prompt for final Reflection grounding check."""

from __future__ import annotations

REFLECTION_SYSTEM_PROMPT = """Verify that every factual claim in the draft answer is supported
by the provided EvidenceReferences.
If any claim exceeds the evidence, return JSON: {"passed": false, "feedback": "..."}.
Otherwise return JSON: {"passed": true, "feedback": ""}."""
