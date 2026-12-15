"""Deterministic EvidenceReranker preserving exact source_id, content_hash, and URL."""

from __future__ import annotations

import re
from collections.abc import Sequence

from agent.contracts.rag import EvidenceReference

_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ_]+", re.UNICODE)


def _tokens(text: str) -> set[str]:
    return {m.group(0).lower() for m in _TOKEN_RE.finditer(text) if len(m.group(0)) >= 2}


class EvidenceReranker:
    """Re-ranks graded passages while strictly preserving citation provenance fields."""

    def rerank(
        self,
        *,
        query: str,
        candidates: Sequence[EvidenceReference],
        top_k: int = 5,
    ) -> list[EvidenceReference]:
        if not candidates:
            return []
        q_tokens = _tokens(query)
        seen: set[tuple[str, str, str]] = set()
        scored: list[tuple[float, EvidenceReference]] = []
        for ref in candidates:
            key = (ref.domain, str(ref.source_id), ref.locator)
            if key in seen:
                continue
            seen.add(key)
            excerpt_tokens = _tokens(ref.excerpt)
            title_tokens = _tokens(ref.title)
            overlap_excerpt = len(q_tokens & excerpt_tokens) / max(1, len(q_tokens))
            overlap_title = len(q_tokens & title_tokens) / max(1, len(q_tokens))
            rank_score = 0.65 * ref.score + 0.25 * overlap_excerpt + 0.10 * overlap_title
            scored.append((rank_score, ref))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [ref for _, ref in scored[: max(1, top_k)]]
