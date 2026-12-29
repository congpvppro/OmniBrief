"""System prompts and prompt-injection delimiters (`PRM-02`, `TOOL-10`) for `agent/`."""

from __future__ import annotations

from agent.prompts.assistant import (
    ASSISTANT_SYSTEM_PROMPT,
    CLARIFICATION_PROMPT,
    build_assistant_system_prompt,
    wrap_untrusted_tool_output,
)
from agent.prompts.cv import CV_MATCH_SYSTEM_PROMPT, TAILOR_CV_SYSTEM_PROMPT
from agent.prompts.grader import GRADER_SYSTEM_PROMPT, QUERY_REWRITE_SYSTEM_PROMPT
from agent.prompts.intent import INTENT_SYSTEM_PROMPT
from agent.prompts.reflection import REFLECTION_SYSTEM_PROMPT

__all__ = [
    "ASSISTANT_SYSTEM_PROMPT",
    "CLARIFICATION_PROMPT",
    "CV_MATCH_SYSTEM_PROMPT",
    "GRADER_SYSTEM_PROMPT",
    "INTENT_SYSTEM_PROMPT",
    "QUERY_REWRITE_SYSTEM_PROMPT",
    "REFLECTION_SYSTEM_PROMPT",
    "TAILOR_CV_SYSTEM_PROMPT",
    "build_assistant_system_prompt",
    "wrap_untrusted_tool_output",
]
