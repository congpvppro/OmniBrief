"""CRAG QueryRewriter expanding or clarifying empty RAG queries (max 1 retry)."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence

from agent.contracts.rag import ChatModelPort
from agent.prompts.grader import QUERY_REWRITE_SYSTEM_PROMPT

logger = logging.getLogger("omnibrief.agent.rag.query_rewriter")

_SYNONYMS: dict[str, str] = {
    "moe": "Mixture of Experts sparse routing",
    "jd": "job description requirements",
    "cv": "resume experience skills",
    "hạn": "deadline due date before",
    "deadline": "due date confirm before",
    "lương": "salary compensation VND USD",
    "remote": "work from home APAC remote",
}
_FILLER_RE = re.compile(r"\b(cho tôi|giúp tôi|please|find|search|about|về|là gì)\b", re.IGNORECASE)


class QueryRewriter:
    """Generates a single distinct fallback query when internal RAG returns empty."""

    def __init__(self, *, chat_model: ChatModelPort | None = None) -> None:
        self._chat_model = chat_model

    async def rewrite(
        self,
        *,
        original_query: str,
        attempted_queries: Sequence[str] = (),
        is_private: bool = False,
    ) -> str:
        attempted_lower = {q.strip().lower() for q in attempted_queries if q.strip()}
        attempted_lower.add(original_query.strip().lower())

        if self._chat_model is not None and self._chat_model.is_configured and not is_private:
            try:
                resp = await self._chat_model.complete(
                    messages=[
                        {"role": "system", "content": QUERY_REWRITE_SYSTEM_PROMPT},
                        {"role": "user", "content": f"Original query: {original_query}"},
                    ],
                    temperature=0.1,
                )
                candidate = resp.content.strip().strip('"').strip("'")
                if candidate and candidate.lower() not in attempted_lower:
                    return candidate[:300]
            except Exception as exc:
                logger.warning(
                    "query_rewriter_llm_fallback",
                    extra={"error_type": type(exc).__name__},
                )

        stripped = _FILLER_RE.sub(" ", original_query)
        cleaned = " ".join(stripped.split()).strip() or original_query.strip()
        expansions = [extra for key, extra in _SYNONYMS.items() if key in cleaned.lower()]
        if expansions:
            rewritten = f"{cleaned} {' '.join(expansions[:2])}".strip()
        elif cleaned.lower() not in attempted_lower:
            rewritten = cleaned
        else:
            rewritten = f"{cleaned} details requirements summary"
        return rewritten[:300]
