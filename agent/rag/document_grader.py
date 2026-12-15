"""CRAG DocumentGrader filtering noisy or off-topic retrieved passages."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence

from agent.contracts.rag import ChatModelPort, EvidenceReference
from agent.prompts.assistant import wrap_untrusted_tool_output
from agent.prompts.grader import GRADER_SYSTEM_PROMPT

logger = logging.getLogger("omnibrief.agent.rag.document_grader")

_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ_]+", re.UNICODE)
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "what",
        "which",
        "are",
        "của",
        "và",
        "là",
        "có",
        "cho",
        "nào",
        "gì",
        "về",
        "trong",
        "tôi",
    }
)


def _content_tokens(text: str) -> set[str]:
    return {
        m.group(0).lower()
        for m in _TOKEN_RE.finditer(text)
        if len(m.group(0)) >= 2 and m.group(0).lower() not in _STOPWORDS
    }


def _lexical_overlap_ratio(query_tokens: set[str], ref: EvidenceReference) -> float:
    if not query_tokens:
        return 0.0
    haystack = f"{ref.title}\n{ref.excerpt}".lower()
    hits = sum(1 for tok in query_tokens if tok in haystack)
    return hits / len(query_tokens)


class DocumentGrader:
    """Filters retrieved `EvidenceReference` candidates to keep only query-relevant passages."""

    def __init__(
        self,
        *,
        chat_model: ChatModelPort | None = None,
        min_semantic_score: float = 0.68,
        min_overlap_ratio: float = 0.2,
    ) -> None:
        self._chat_model = chat_model
        self._min_semantic_score = min_semantic_score
        self._min_overlap_ratio = min_overlap_ratio

    async def grade(
        self,
        *,
        query: str,
        candidates: Sequence[EvidenceReference],
    ) -> list[EvidenceReference]:
        if not candidates:
            return []

        query_tokens = _content_tokens(query)
        survivors: list[EvidenceReference] = []
        for ref in candidates:
            overlap = _lexical_overlap_ratio(query_tokens, ref)
            # Keep strong semantic hits OR passages with clear lexical grounding + baseline score
            if ref.score >= self._min_semantic_score or (
                overlap >= self._min_overlap_ratio and ref.score >= 0.25
            ):
                survivors.append(ref)

        if (
            self._chat_model is not None
            and self._chat_model.is_configured
            and len(survivors) > 1
            and all(ref.domain not in {"email", "cv"} for ref in survivors)
        ):
            try:
                passages = "\n".join(
                    f"[{idx}] {ref.title}: {ref.excerpt[:300]}" for idx, ref in enumerate(survivors)
                )
                wrapped = wrap_untrusted_tool_output(
                    tool_name="document_grader", payload_json=passages
                )
                resp = await self._chat_model.complete(
                    messages=[
                        {"role": "system", "content": GRADER_SYSTEM_PROMPT},
                        {"role": "user", "content": f"Query: {query}\n\n{wrapped}"},
                    ],
                    temperature=0.0,
                )
                parsed = json.loads(resp.content.strip())
                raw_indices = parsed.get("relevant_indices") if isinstance(parsed, dict) else None
                if isinstance(raw_indices, list):
                    kept = [
                        survivors[int(i)]
                        for i in raw_indices
                        if isinstance(i, int) and 0 <= i < len(survivors)
                    ]
                    if kept:
                        return kept
            except Exception as exc:
                logger.warning(
                    "document_grader_llm_fallback",
                    extra={"error_type": type(exc).__name__},
                )
                return survivors

        return survivors
