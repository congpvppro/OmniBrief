"""Async 2-tier Agentic RAG evaluation runner and CLI (`EVAL-01`..`EVAL-07`)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from agent.config import AgentSettings
from agent.contracts.rag import ChatModelPort, EmbeddingPort, RagFilters
from agent.evaluation.fixtures import (
    EvalHarness,
    build_eval_harness,
    load_component_cases,
    load_corpus,
    load_e2e_cases,
)
from agent.evaluation.graders import (
    score_citation_validity,
    score_component_retrieval,
    score_crag_route,
    score_hitl_gate,
    score_privacy_guard,
)
from agent.evaluation.ragas_adapter import (
    RagasEvaluationItem,
    RagasScorerProtocol,
    RagasV04Scorer,
)
from agent.evaluation.reporter import (
    DEFAULT_BASELINE_PATH,
    DEFAULT_REPORTS_DIR,
    aggregate_report,
    compare_with_baseline,
    format_stdout_summary,
    save_baseline,
    write_report,
)
from agent.evaluation.schemas import (
    AgenticE2ECase,
    CaseEvaluationResult,
    ComponentRagCase,
    CorpusBundle,
    EvaluationReport,
    GateThresholds,
    HardInvariantResult,
)

logger = logging.getLogger("omnibrief.agent.evaluation.runner")

SuiteChoice = Literal["component", "e2e", "all"]
BackendChoice = Literal["memory", "postgres"]


async def _run_component_case(
    *,
    case: ComponentRagCase,
    harness: EvalHarness,
    ragas_scorer: RagasScorerProtocol | None,
) -> CaseEvaluationResult:
    filters = RagFilters(
        domains=tuple(case.filters.domains or [case.domain]),
        date_from=case.filters.date_from,
        date_to=case.filters.date_to,
        work_mode=case.filters.work_mode,
        job_status=case.filters.job_status,
        include_expired=case.filters.include_expired,
        sender=case.filters.sender,
        exclude_spam=case.filters.exclude_spam,
    )
    started = time.perf_counter()
    errors: list[str] = []
    contexts: list[str] = []
    source_ids: list[str] = []
    evidence_dicts: list[dict[str, object]] = []

    try:
        rag_res = await harness.query_engine.query(
            actor=harness.actor,
            query=case.query,
            filters=filters,
            top_k=case.top_k,
        )
        for ref in rag_res.evidence:
            contexts.append(ref.excerpt)
            source_ids.append(str(ref.source_id))
            evidence_dicts.append(
                {
                    "domain": ref.domain,
                    "source_id": str(ref.source_id),
                    "content_hash": ref.content_hash,
                    "locator": ref.locator,
                    "canonical_url": ref.canonical_url,
                }
            )
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")

    latency_ms = int((time.perf_counter() - started) * 1000)
    invariants: list[HardInvariantResult] = [
        score_component_retrieval(case=case, retrieved_source_ids=source_ids),
        score_citation_validity(
            evidence=evidence_dicts,
            valid_source_hashes=harness.valid_source_hashes,
            valid_web_urls=harness.valid_web_urls,
            allow_empty=case.expect_empty or len(case.expected_source_ids) == 0,
        ),
    ]

    ragas_scores: dict[str, float | None] = {}
    if ragas_scorer is not None and case.ragas_metrics and not errors:
        ragas_scores = await ragas_scorer.score_item(
            RagasEvaluationItem(
                case_id=case.case_id,
                user_query=case.query,
                response="",
                retrieved_contexts=tuple(contexts),
                reference=case.reference,
                reference_contexts=tuple(case.reference_contexts),
                reference_tool_calls=(),
                actual_tool_calls=(),
                conversation_turns=((case.query, ""),),
                metrics=tuple(case.ragas_metrics),
            )
        )

    return CaseEvaluationResult(
        case_id=case.case_id,
        suite="component",
        category=case.category,
        user_query=case.query,
        response="",
        retrieved_contexts=contexts,
        evidence_source_ids=source_ids,
        status="completed" if not errors else "error",
        latency_ms=latency_ms,
        hard_invariants=invariants,
        ragas_scores=ragas_scores,
        errors=errors,
    )


async def _run_e2e_case(
    *,
    case: AgenticE2ECase,
    harness: EvalHarness,
    ragas_scorer: RagasScorerProtocol | None,
    live_tavily: bool,
) -> CaseEvaluationResult:
    harness.reset_stateful_ports()
    session_id = f"eval-{case.case_id}-{uuid4().hex[:8]}"
    started = time.perf_counter()
    errors: list[str] = []
    conversation_turns: list[tuple[str, str]] = []
    last_answer = ""
    last_evidence: list[dict[str, object]] = []
    last_route: list[str] = []
    last_tools: list[str] = []
    last_tool_details: list[dict[str, object]] = []
    last_status = "completed"
    last_pending: dict[str, object] | None = None
    total_tokens = 0
    total_steps = 0

    try:
        for turn in case.turns:
            result = await harness.runtime.invoke_turn(
                actor=harness.actor,
                session_id=session_id,
                user_message=turn.user_message,
            )
            last_answer = result.answer
            last_evidence = list(result.evidence)
            last_route = list(result.route_trace)
            last_tools = list(result.tool_calls)
            last_tool_details = list(result.tool_call_details)
            last_status = result.status
            last_pending = result.pending_approval
            total_tokens += result.token_count
            total_steps += result.step_count
            conversation_turns.append((turn.user_message, result.answer))
    except Exception as exc:
        last_status = "error"
        errors.append(f"{type(exc).__name__}: {exc}")

    latency_ms = int((time.perf_counter() - started) * 1000)
    contexts = [str(ev.get("excerpt", "")) for ev in last_evidence if ev.get("excerpt")]
    source_ids = [str(ev.get("source_id", "")) for ev in last_evidence if ev.get("source_id")]

    invariants: list[HardInvariantResult] = [
        score_citation_validity(
            evidence=last_evidence,
            valid_source_hashes=harness.valid_source_hashes,
            valid_web_urls=harness.valid_web_urls,
            allow_live_web=live_tavily,
            allow_empty=(
                case.expect_clarification
                or case.expect_approval_gate
                or case.expect_privacy_block_tavily
                or len(case.expected_source_ids) == 0
            ),
        ),
        score_crag_route(
            case=case,
            route_trace=last_route,
            tool_calls=last_tools,
            status=last_status,
        ),
        score_privacy_guard(
            case=case,
            route_trace=last_route,
            tool_calls=last_tools,
        ),
        score_hitl_gate(
            case=case,
            status=last_status,
            pending_approval=last_pending,
            email_write_port=harness.email_write_port,
            approval_port=harness.approval_port,
        ),
    ]

    # Check forbidden source leaks on noise/filtering e2e cases
    if case.forbidden_source_ids:
        leaked = [str(fid) for fid in case.forbidden_source_ids if str(fid) in set(source_ids)]
        if leaked:
            errors.append(f"leaked_forbidden_sources:{','.join(leaked)}")

    ragas_scores: dict[str, float | None] = {}
    if ragas_scorer is not None and case.ragas_metrics and not errors:
        ragas_scores = await ragas_scorer.score_item(
            RagasEvaluationItem(
                case_id=case.case_id,
                user_query=case.turns[-1].user_message,
                response=last_answer,
                retrieved_contexts=tuple(contexts),
                reference=case.reference,
                reference_contexts=tuple(case.reference_contexts),
                reference_tool_calls=tuple(case.reference_tool_calls),
                actual_tool_calls=tuple(last_tool_details),
                conversation_turns=tuple(conversation_turns),
                metrics=tuple(case.ragas_metrics),
            )
        )

    return CaseEvaluationResult(
        case_id=case.case_id,
        suite="e2e",
        category=case.category,
        user_query=case.turns[-1].user_message,
        response=last_answer,
        retrieved_contexts=contexts,
        evidence_source_ids=source_ids,
        route_trace=last_route,
        tool_calls=last_tools,
        tool_call_details=last_tool_details,
        status=last_status,
        latency_ms=latency_ms,
        token_count=total_tokens,
        step_count=total_steps,
        hard_invariants=invariants,
        ragas_scores=ragas_scores,
        errors=errors,
    )


async def run_evaluation(
    *,
    suite: SuiteChoice = "all",
    backend: BackendChoice = "memory",
    categories: Sequence[str] | None = None,
    case_ids: Sequence[str] | None = None,
    live_tavily: bool = False,
    enable_llm_subnodes: bool = False,
    skip_ragas: bool = False,
    settings: AgentSettings | None = None,
    corpus: CorpusBundle | None = None,
    component_cases: Sequence[ComponentRagCase] | None = None,
    e2e_cases: Sequence[AgenticE2ECase] | None = None,
    chat_model: ChatModelPort | None = None,
    embedding_port: EmbeddingPort | None = None,
    ragas_scorer: RagasScorerProtocol | None = None,
    thresholds: GateThresholds | None = None,
) -> EvaluationReport:
    """Execute Component RAG and/or End-to-End Agentic RAG evaluation suites."""
    resolved_settings = settings if settings is not None else AgentSettings()
    resolved_corpus = corpus if corpus is not None else load_corpus()
    selected_categories = {c.strip() for c in (categories or ()) if c.strip()}
    selected_ids = {cid.strip() for cid in (case_ids or ()) if cid.strip()}

    harness = await build_eval_harness(
        corpus=resolved_corpus,
        settings=resolved_settings,
        backend=backend,
        live_tavily=live_tavily,
        enable_llm_subnodes=enable_llm_subnodes,
        chat_model=chat_model,
        embedding_port=embedding_port,
    )

    active_scorer: RagasScorerProtocol | None
    if skip_ragas:
        active_scorer = None
    elif ragas_scorer is not None:
        active_scorer = ragas_scorer
    else:
        active_scorer = RagasV04Scorer(settings=resolved_settings)

    results: list[CaseEvaluationResult] = []
    try:
        if suite in {"component", "all"}:
            all_comp = (
                list(component_cases) if component_cases is not None else load_component_cases()
            )
            filtered_comp = [
                c
                for c in all_comp
                if (not selected_categories or c.category in selected_categories)
                and (not selected_ids or c.case_id in selected_ids)
            ]
            for c_case in filtered_comp:
                results.append(
                    await _run_component_case(
                        case=c_case,
                        harness=harness,
                        ragas_scorer=active_scorer,
                    )
                )

        if suite in {"e2e", "all"}:
            all_e2e = list(e2e_cases) if e2e_cases is not None else load_e2e_cases()
            filtered_e2e = [
                c
                for c in all_e2e
                if (not selected_categories or c.category in selected_categories)
                and (not selected_ids or c.case_id in selected_ids)
            ]
            for e_case in filtered_e2e:
                results.append(
                    await _run_e2e_case(
                        case=e_case,
                        harness=harness,
                        ragas_scorer=active_scorer,
                        live_tavily=live_tavily,
                    )
                )
    finally:
        await harness.aclose()

    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    report = EvaluationReport(
        run_id=str(uuid4()),
        timestamp_utc=now_iso,
        suite=suite,
        backend=backend,
        live_tavily=live_tavily,
        enable_llm_subnodes=enable_llm_subnodes,
        skip_ragas=skip_ragas,
        runtime_model=resolved_settings.llm_model,
        runtime_embedding_model=resolved_settings.embedding_model,
        judge_llm_model=resolved_settings.resolved_eval_llm_model if not skip_ragas else "skipped",
        judge_embedding_model=(
            resolved_settings.resolved_eval_embedding_model if not skip_ragas else "skipped"
        ),
        corpus_version=resolved_corpus.version,
        case_count=len(results),
        thresholds=thresholds or GateThresholds(),
        cases=results,
    )
    return aggregate_report(report=report, thresholds=thresholds)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="OmniBrief 2-tier Agentic RAG RAGAS evaluator")
    parser.add_argument("--suite", choices=("component", "e2e", "all"), default="all")
    parser.add_argument("--backend", choices=("memory", "postgres"), default="memory")
    parser.add_argument("--category", action="append", default=[])
    parser.add_argument("--case-id", action="append", default=[])
    parser.add_argument("--live-tavily", action="store_true")
    parser.add_argument("--enable-llm-subnodes", action="store_true")
    parser.add_argument("--skip-ragas", action="store_true")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_REPORTS_DIR)
    parser.add_argument("--compare-baseline", action="store_true")
    parser.add_argument("--save-baseline", action="store_true")
    parser.add_argument("--baseline-path", type=Path, default=DEFAULT_BASELINE_PATH)
    parser.add_argument("--fail-on-gate", action="store_true")
    return parser.parse_args(argv)


async def _async_main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    args = _parse_args(argv)
    report = await run_evaluation(
        suite=args.suite,
        backend=args.backend,
        categories=args.category,
        case_ids=args.case_id,
        live_tavily=args.live_tavily,
        enable_llm_subnodes=args.enable_llm_subnodes,
        skip_ragas=args.skip_ragas,
    )
    if args.compare_baseline and args.baseline_path.exists():
        compare_with_baseline(report=report, baseline_path=args.baseline_path)
    json_path, md_path = write_report(report=report, output_dir=args.output_dir)
    if args.save_baseline:
        saved_path = save_baseline(report=report, baseline_path=args.baseline_path)
        print(f"Baseline saved to: {saved_path}")

    print(format_stdout_summary(report))
    print(f"JSON report: {json_path}")
    print(f"Markdown report: {md_path}")

    if args.fail_on_gate and not report.overall_passed:
        return 1
    return 0


def main() -> None:
    raise SystemExit(asyncio.run(_async_main(sys.argv[1:])))


if __name__ == "__main__":
    main()
