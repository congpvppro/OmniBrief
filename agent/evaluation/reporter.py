"""Aggregation, baseline regression comparison, and JSON/Markdown report writer."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path

from agent.evaluation.graders import evaluate_gates
from agent.evaluation.schemas import (
    BaselineComparison,
    BaselineMetricDelta,
    CaseEvaluationResult,
    CategorySummary,
    EvaluationReport,
    GateThresholds,
    MetricAggregate,
)

DEFAULT_REPORTS_DIR = Path(__file__).resolve().parent / "reports"
DEFAULT_BASELINE_PATH = Path(__file__).resolve().parent / "baseline.json"
_RAGAS_REGRESSION_TOLERANCE = 0.05


def _compute_stats(values: list[float]) -> tuple[float, float, float, float]:
    n = len(values)
    mean = sum(values) / n
    variance = sum((v - mean) ** 2 for v in values) / n if n > 1 else 0.0
    return mean, math.sqrt(variance), min(values), max(values)


def aggregate_report(
    *,
    report: EvaluationReport,
    thresholds: GateThresholds | None = None,
) -> EvaluationReport:
    """Populate metric aggregates, category summaries, and release-gate pass/fail status."""
    hard_buckets: dict[str, list[float]] = defaultdict(list)
    ragas_buckets: dict[str, list[float]] = defaultdict(list)
    cat_cases: dict[tuple[str, str], list[CaseEvaluationResult]] = defaultdict(list)

    for case in report.cases:
        cat_cases[(case.suite, case.category)].append(case)
        for inv in case.hard_invariants:
            hard_buckets[inv.name].append(inv.score)
        for metric_name, val in case.ragas_scores.items():
            if val is not None and math.isfinite(val):
                ragas_buckets[metric_name].append(float(val))

    aggregates: dict[str, MetricAggregate] = {}
    for name, vals in sorted(hard_buckets.items()):
        mean, std, lo, hi = _compute_stats(vals)
        aggregates[name] = MetricAggregate(
            name=name,
            kind="hard_invariant",
            mean=round(mean, 4),
            std=round(std, 4),
            min_value=round(lo, 4),
            max_value=round(hi, 4),
            count=len(vals),
        )
    for name, vals in sorted(ragas_buckets.items()):
        mean, std, lo, hi = _compute_stats(vals)
        aggregates[name] = MetricAggregate(
            name=name,
            kind="ragas",
            mean=round(mean, 4),
            std=round(std, 4),
            min_value=round(lo, 4),
            max_value=round(hi, 4),
            count=len(vals),
        )

    summaries: list[CategorySummary] = []
    for (suite, category), items in sorted(cat_cases.items()):
        per_metric: dict[str, list[float]] = defaultdict(list)
        for item in items:
            for inv in item.hard_invariants:
                per_metric[inv.name].append(inv.score)
            for m_name, m_val in item.ragas_scores.items():
                if m_val is not None and math.isfinite(m_val):
                    per_metric[m_name].append(float(m_val))
        avg_lat = sum(it.latency_ms for it in items) / len(items)
        avg_tok = sum(it.token_count for it in items) / len(items)
        summaries.append(
            CategorySummary(
                category=category,
                suite="component" if suite == "component" else "e2e",
                case_count=len(items),
                avg_latency_ms=round(avg_lat, 1),
                avg_tokens=round(avg_tok, 1),
                metrics={k: round(sum(v) / len(v), 4) for k, v in sorted(per_metric.items())},
            )
        )

    report.metric_aggregates = aggregates
    report.category_summaries = summaries
    passed, failures = evaluate_gates(report=report, thresholds=thresholds)
    report.overall_passed = passed
    report.gate_failures = failures
    return report


def compare_with_baseline(
    *,
    report: EvaluationReport,
    baseline_path: Path = DEFAULT_BASELINE_PATH,
) -> BaselineComparison:
    """Compare current aggregated metrics against a versioned baseline JSON snapshot."""
    baseline_raw = json.loads(baseline_path.read_text(encoding="utf-8"))
    baseline = EvaluationReport.model_validate(baseline_raw)
    deltas: list[BaselineMetricDelta] = []
    has_regression = False

    for name, current_agg in sorted(report.metric_aggregates.items()):
        base_agg = baseline.metric_aggregates.get(name)
        if base_agg is None:
            continue
        delta = round(current_agg.mean - base_agg.mean, 4)
        regressed = (
            delta < 0.0
            if current_agg.kind == "hard_invariant"
            else delta < -_RAGAS_REGRESSION_TOLERANCE
        )
        if regressed:
            has_regression = True
        deltas.append(
            BaselineMetricDelta(
                name=name,
                kind=current_agg.kind,
                baseline=base_agg.mean,
                current=current_agg.mean,
                delta=delta,
                regressed=regressed,
            )
        )

    comparison = BaselineComparison(
        baseline_path=str(baseline_path),
        baseline_timestamp=baseline.timestamp_utc,
        deltas=deltas,
        has_regression=has_regression,
    )
    report.baseline_comparison = comparison
    return comparison


def render_markdown_report(report: EvaluationReport) -> str:
    """Render a concise Markdown summary suitable for PR review or local inspection."""
    status_label = "PASS" if report.overall_passed else "FAIL"
    lines = [
        f"# OmniBrief Agentic RAG Evaluation Report — {status_label}",
        "",
        f"- **Run ID:** `{report.run_id}`",
        f"- **Timestamp (UTC):** `{report.timestamp_utc}`",
        f"- **Suite:** `{report.suite}` | **Backend:** `{report.backend}` | "
        f"**Cases:** `{report.case_count}`",
        f"- **Runtime LLM / Embedding:** `{report.runtime_model}` / "
        f"`{report.runtime_embedding_model}`",
        f"- **Judge LLM / Embedding:** `{report.judge_llm_model}` / "
        f"`{report.judge_embedding_model}`",
        f"- **Options:** `enable_llm_subnodes={report.enable_llm_subnodes}`, "
        f"`live_tavily={report.live_tavily}`, `skip_ragas={report.skip_ragas}`",
        f"- **Corpus Version:** `{report.corpus_version}`",
        "",
        "## Aggregated Metrics & Release Gates",
        "",
        "| Metric | Kind | Mean | Std | Min | Max | N | Gate | Status |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]

    for agg in report.metric_aggregates.values():
        gate_str = f"{agg.threshold:.2f}" if agg.threshold is not None else "—"
        st = "PASS" if agg.passed else "FAIL"
        lines.append(
            f"| `{agg.name}` | {agg.kind} | {agg.mean:.4f} | {agg.std:.4f} | "
            f"{agg.min_value:.4f} | {agg.max_value:.4f} | {agg.count} | {gate_str} | {st} |"
        )

    if report.gate_failures:
        lines.extend(["", "## Gate Failures", ""])
        for failure in report.gate_failures:
            lines.append(f"- {failure}")

    if report.baseline_comparison is not None:
        lines.extend(
            [
                "",
                f"## Baseline Comparison (`{report.baseline_comparison.baseline_timestamp}`)",
                "",
                "| Metric | Baseline | Current | Delta | Regressed |",
                "| --- | ---: | ---: | ---: | --- |",
            ]
        )
        for d in report.baseline_comparison.deltas:
            reg = "YES" if d.regressed else "no"
            lines.append(
                f"| `{d.name}` | {d.baseline:.4f} | {d.current:.4f} | {d.delta:+.4f} | {reg} |"
            )

    lines.extend(
        [
            "",
            "## Category Breakdown",
            "",
            "| Suite | Category | Cases | Avg Latency (ms) | Avg Tokens |",
            "| --- | --- | ---: | ---: | ---: |",
        ]
    )
    for cat in report.category_summaries:
        lines.append(
            f"| {cat.suite} | `{cat.category}` | {cat.case_count} | "
            f"{cat.avg_latency_ms:.1f} | {cat.avg_tokens:.1f} |"
        )

    failed_cases = [
        c for c in report.cases if c.errors or any(not inv.passed for inv in c.hard_invariants)
    ]
    if failed_cases:
        lines.extend(["", "## Cases with Errors or Hard Invariant Failures", ""])
        for c in failed_cases:
            bad_invs = [f"{i.name} ({i.detail})" for i in c.hard_invariants if not i.passed]
            details = "; ".join([*bad_invs, *c.errors])
            lines.append(f"- **`{c.case_id}`** (`{c.category}`): {details}")

    lines.append("")
    return "\n".join(lines)


def write_report(
    *,
    report: EvaluationReport,
    output_dir: Path = DEFAULT_REPORTS_DIR,
) -> tuple[Path, Path]:
    """Persist JSON and Markdown evaluation reports to `output_dir`."""
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{report.timestamp_utc.replace(':', '').replace('-', '')}_{report.suite}"
    json_path = output_dir / f"{stem}.json"
    md_path = output_dir / f"{stem}.md"
    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    md_path.write_text(render_markdown_report(report), encoding="utf-8")
    return json_path, md_path


def save_baseline(
    *,
    report: EvaluationReport,
    baseline_path: Path = DEFAULT_BASELINE_PATH,
) -> Path:
    """Save the current report snapshot as the versioned regression baseline."""
    baseline_path.parent.mkdir(parents=True, exist_ok=True)
    baseline_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return baseline_path


def format_stdout_summary(report: EvaluationReport) -> str:
    """Format a compact terminal summary table for CLI output."""
    header = (
        f"Eval [{report.suite}] status={'PASS' if report.overall_passed else 'FAIL'} "
        f"cases={report.case_count} backend={report.backend} "
        f"judge={report.judge_llm_model}"
    )
    lines = [header, "-" * len(header)]
    for agg in report.metric_aggregates.values():
        flag = "PASS" if agg.passed else "FAIL"
        gate = f"{agg.threshold:.2f}" if agg.threshold is not None else "n/a"
        lines.append(
            f"  {agg.name:<28} {agg.kind:<14} mean={agg.mean:.4f} (n={agg.count:>2}, "
            f"gate={gate}) [{flag}]"
        )
    if report.gate_failures:
        lines.append("Gate failures:")
        for fail in report.gate_failures:
            lines.append(f"  - {fail}")
    if report.baseline_comparison and report.baseline_comparison.has_regression:
        lines.append("Baseline regressions detected!")
    return "\n".join(lines)
