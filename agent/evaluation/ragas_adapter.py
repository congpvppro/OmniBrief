"""RAGAS v0.4+ scoring adapter using `llm_factory`, `OpenAIEmbeddings`, and `collections`."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from agent.config import AgentSettings
from agent.evaluation.schemas import ExpectedToolCall, RagasMetricName

logger = logging.getLogger("omnibrief.agent.evaluation.ragas_adapter")


@dataclass(frozen=True)
class RagasEvaluationItem:
    """Normalized record passed from the runner to any `RagasScorerProtocol` implementation."""

    case_id: str
    user_query: str
    response: str
    retrieved_contexts: tuple[str, ...]
    reference: str
    reference_contexts: tuple[str, ...]
    reference_tool_calls: tuple[ExpectedToolCall, ...]
    actual_tool_calls: tuple[dict[str, Any], ...]
    conversation_turns: tuple[tuple[str, str], ...]
    metrics: tuple[RagasMetricName, ...]


class RagasScorerProtocol(Protocol):
    """Port abstracting RAGAS LLM-as-a-Judge scoring so unit tests stay offline (`EVAL-05`)."""

    async def score_item(self, item: RagasEvaluationItem) -> dict[str, float | None]: ...


def build_ragas_messages(item: RagasEvaluationItem) -> list[Any]:
    """Convert an evaluation trajectory into RAGAS `HumanMessage`/`AIMessage`/`ToolMessage`."""
    from ragas.messages import AIMessage, HumanMessage, ToolCall, ToolMessage

    messages: list[Any] = []
    prior_turns = item.conversation_turns[:-1] if len(item.conversation_turns) > 1 else ()
    for user_text, assistant_text in prior_turns:
        messages.append(HumanMessage(content=user_text))
        if assistant_text:
            messages.append(AIMessage(content=assistant_text))

    messages.append(HumanMessage(content=item.user_query))
    if item.actual_tool_calls:
        tool_call_objs = [
            ToolCall(
                name=str(tc.get("name", "")),
                args=dict(tc.get("arguments") or {}),
            )
            for tc in item.actual_tool_calls
            if tc.get("name")
        ]
        if tool_call_objs:
            messages.append(AIMessage(content="", tool_calls=tool_call_objs))
        for tc in item.actual_tool_calls:
            raw_out = tc.get("output")
            if raw_out is not None:
                messages.append(ToolMessage(content=str(raw_out)[:1500]))
    messages.append(AIMessage(content=item.response))
    return messages


def build_reference_tool_calls(
    expected: Sequence[ExpectedToolCall],
) -> list[Any]:
    """Convert schema `ExpectedToolCall` entries into RAGAS `ToolCall` objects."""
    from ragas.messages import ToolCall

    return [ToolCall(name=tc.name, args=dict(tc.arguments)) for tc in expected]


def _extract_numeric_score(result: Any) -> float | None:
    raw = getattr(result, "value", result)
    if raw is None or isinstance(raw, bool):
        return float(raw) if isinstance(raw, bool) else None
    try:
        num = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(num):
        return None
    return max(0.0, min(1.0, round(num, 4)))


class RagasV04Scorer:
    """Live RAGAS v0.4+ scorer targeting OpenAI-compatible `EVAL_LLM_*` & `EVAL_EMBEDDING_*`."""

    def __init__(self, *, settings: AgentSettings) -> None:
        self._settings = settings
        self._semaphore = asyncio.Semaphore(settings.eval_max_workers)
        self._metrics_cache: dict[str, Any] = {}
        self._initialized = False

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        from openai import AsyncOpenAI
        from ragas.embeddings import OpenAIEmbeddings
        from ragas.llms import llm_factory
        from ragas.metrics.collections import (
            AgentGoalAccuracyWithReference,
            AnswerRelevancy,
            ContextPrecisionWithReference,
            ContextRecall,
            FactualCorrectness,
            Faithfulness,
            ToolCallAccuracy,
        )

        llm_key = self._settings.resolved_eval_llm_api_key
        if llm_key is None:
            raise RuntimeError(
                "EVAL_LLM_API_KEY (or fallback LLM_API_KEY) must be configured to run RAGAS."
            )
        emb_key = self._settings.resolved_eval_embedding_api_key
        if emb_key is None:
            raise RuntimeError(
                "EVAL_EMBEDDING_API_KEY (or fallback EMBEDDING_API_KEY) must be configured "
                "to run RAGAS AnswerRelevancy."
            )

        llm_client = AsyncOpenAI(
            api_key=llm_key.get_secret_value(),
            base_url=self._settings.resolved_eval_llm_base_url,
            timeout=120.0,
            max_retries=self._settings.eval_max_retries,
        )
        emb_client = AsyncOpenAI(
            api_key=emb_key.get_secret_value(),
            base_url=self._settings.resolved_eval_embedding_base_url,
            timeout=60.0,
            max_retries=self._settings.eval_max_retries,
        )

        judge_llm = llm_factory(
            model=self._settings.resolved_eval_llm_model,
            provider="openai",
            client=llm_client,
            max_tokens=2048,
        )
        judge_embeddings = OpenAIEmbeddings(
            client=emb_client,
            model=self._settings.resolved_eval_embedding_model,
        )

        self._metrics_cache = {
            "context_precision": ContextPrecisionWithReference(llm=judge_llm),
            "context_recall": ContextRecall(llm=judge_llm),
            "faithfulness": Faithfulness(llm=judge_llm),
            "response_relevancy": AnswerRelevancy(
                llm=judge_llm,
                embeddings=judge_embeddings,
                strictness=1,
            ),
            "factual_correctness": FactualCorrectness(llm=judge_llm),
            "tool_call_accuracy": ToolCallAccuracy(strict_order=False),
            "agent_goal_accuracy": AgentGoalAccuracyWithReference(llm=judge_llm),
        }
        self._initialized = True

    async def _score_single_metric(
        self,
        *,
        metric_name: RagasMetricName,
        item: RagasEvaluationItem,
    ) -> float | None:
        metric = self._metrics_cache[metric_name]
        contexts = list(item.retrieved_contexts)
        try:
            async with self._semaphore:
                if metric_name == "context_precision":
                    if not contexts:
                        return 1.0 if not item.reference_contexts else 0.0
                    res = await metric.ascore(
                        user_input=item.user_query,
                        reference=item.reference,
                        retrieved_contexts=contexts,
                    )
                elif metric_name == "context_recall":
                    if not contexts:
                        return 0.0
                    res = await metric.ascore(
                        user_input=item.user_query,
                        retrieved_contexts=contexts,
                        reference=item.reference,
                    )
                elif metric_name == "faithfulness":
                    if not contexts or not item.response.strip():
                        return None
                    res = await metric.ascore(
                        user_input=item.user_query,
                        response=item.response,
                        retrieved_contexts=contexts,
                    )
                elif metric_name == "response_relevancy":
                    if not item.response.strip():
                        return 0.0
                    res = await metric.ascore(
                        user_input=item.user_query,
                        response=item.response,
                    )
                elif metric_name == "factual_correctness":
                    if not item.response.strip():
                        return 0.0
                    res = await metric.ascore(
                        response=item.response,
                        reference=item.reference,
                    )
                elif metric_name == "tool_call_accuracy":
                    if not item.reference_tool_calls:
                        return None
                    ragas_msgs = build_ragas_messages(item)
                    ref_calls = build_reference_tool_calls(item.reference_tool_calls)
                    res = await metric.ascore(
                        user_input=ragas_msgs,
                        reference_tool_calls=ref_calls,
                    )
                elif metric_name == "agent_goal_accuracy":
                    ragas_msgs = build_ragas_messages(item)
                    res = await metric.ascore(
                        user_input=ragas_msgs,
                        reference=item.reference,
                    )
                else:
                    return None
        except Exception as exc:
            logger.warning(
                "ragas_metric_failed",
                extra={
                    "case_id": item.case_id,
                    "metric": metric_name,
                    "error_type": type(exc).__name__,
                    "detail": str(exc)[:240],
                },
            )
            return None
        return _extract_numeric_score(res)

    async def score_item(self, item: RagasEvaluationItem) -> dict[str, float | None]:
        """Score all configured RAGAS metrics for a single evaluated case."""
        if not item.metrics:
            return {}
        self._ensure_initialized()
        scores: dict[str, float | None] = {}
        for metric_name in item.metrics:
            scores[metric_name] = await self._score_single_metric(
                metric_name=metric_name,
                item=item,
            )
        return scores
