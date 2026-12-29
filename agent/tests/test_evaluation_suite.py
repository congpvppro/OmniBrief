"""Offline unit tests for the 2-tier RAGAS v0.4 Agentic RAG evaluation suite (`EVAL-05`)."""

from __future__ import annotations

import math
from collections import Counter
from pathlib import Path
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver

from agent.config import AgentSettings
from agent.contracts.actor import AgentActor
from agent.contracts.rag import ChatModelResponse, ToolCallRequest
from agent.evaluation.fixtures import (
    EvalApprovalPort,
    EvalEmailWritePort,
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
    _extract_numeric_score,
    build_ragas_messages,
    build_reference_tool_calls,
)
from agent.evaluation.reporter import (
    aggregate_report,
    compare_with_baseline,
    render_markdown_report,
    save_baseline,
    write_report,
)
from agent.evaluation.runner import run_evaluation
from agent.evaluation.schemas import (
    AgenticE2ECase,
    AgenticTurnInput,
    ComponentRagCase,
    ExpectedToolCall,
    GateThresholds,
)
from agent.rag.index import InMemoryChunkStore
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.tests.test_assistant_graph import _ScriptedChatModel
from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort
from agent.tests.test_wave1_tools_and_crag import (
    _FakeEmailReadPort,
    _FakeJobsPort,
    _FakeNewsPort,
    _FakeWebSearchPort,
)
from agent.workflows.graph import AssistantRuntime


class _FakeRagasScorer:
    def __init__(self, default_score: float = 0.9) -> None:
        self._default_score = default_score
        self.seen_items: list[RagasEvaluationItem] = []

    async def score_item(self, item: RagasEvaluationItem) -> dict[str, float | None]:
        self.seen_items.append(item)
        return {metric: self._default_score for metric in item.metrics}


def test_golden_datasets_integrity_and_distribution() -> None:
    corpus = load_corpus()
    comp_cases = load_component_cases()
    e2e_cases = load_e2e_cases()

    assert len(corpus.articles) == 8
    assert len(corpus.jobs) == 7
    assert len(corpus.emails) == 8
    assert len(corpus.tavily_recorded_hits) >= 2

    all_corpus_ids = (
        {a.id for a in corpus.articles}
        | {j.id for j in corpus.jobs}
        | {e.id for e in corpus.emails}
        | {corpus.master_cv.id}
    )

    assert len(comp_cases) == 16
    assert len({c.case_id for c in comp_cases}) == 16
    comp_dist = Counter(c.category for c in comp_cases)
    assert comp_dist == {
        "component_news": 4,
        "component_jobs": 4,
        "component_email": 4,
        "component_cv": 4,
    }
    for c in comp_cases:
        assert c.reference.strip()
        for sid in [*c.expected_source_ids, *c.forbidden_source_ids]:
            assert sid in all_corpus_ids, f"Unknown corpus ID {sid} in {c.case_id}"

    assert len(e2e_cases) == 28
    assert len({c.case_id for c in e2e_cases}) == 28
    e2e_dist = Counter(c.category for c in e2e_cases)
    assert e2e_dist == {
        "single_hop_qa": 8,
        "multi_hop_synthesis": 4,
        "crag_recovery": 6,
        "noise_and_filtering": 3,
        "ambiguous_clarification": 2,
        "tools_cv_and_hitl": 3,
        "multi_turn_memory": 2,
    }
    for e in e2e_cases:
        assert e.reference.strip()
        for sid in [*e.expected_source_ids, *e.forbidden_source_ids]:
            assert sid in all_corpus_ids, f"Unknown corpus ID {sid} in {e.case_id}"


async def test_eval_harness_indexes_corpus_and_excludes_spam() -> None:
    corpus = load_corpus()
    harness = await build_eval_harness(
        corpus=corpus,
        settings=AgentSettings(_env_file=None),
        backend="memory",
        chat_model=_ScriptedChatModel([]),
        embedding_port=FakeSemanticEmbeddingPort(),
    )
    try:
        spam_ids = {em.id for em in corpus.emails if em.tray == "spam"}
        assert len(spam_ids) == 2
        for spam_id in spam_ids:
            assert f"email:{spam_id}" not in harness.valid_source_hashes
            chunks = await harness.chunk_store.list_source_chunks(
                owner_id=corpus.owner_id, domain="email", source_id=spam_id
            )
            assert chunks == []

        assert f"cv:{corpus.master_cv.id}" in harness.valid_source_hashes
        cv_chunks = await harness.chunk_store.list_source_chunks(
            owner_id=corpus.owner_id, domain="cv", source_id=corpus.master_cv.id
        )
        assert len(cv_chunks) >= 1
    finally:
        await harness.aclose()


def test_deterministic_graders_cover_pass_and_fail_cases() -> None:
    valid_hashes: dict[str, set[str]] = {"news:1111": {"hash-ok", "hash-summary"}}
    valid_web = {"https://benchmarks.example/omnieval-2026-release"}

    ok_cit = score_citation_validity(
        evidence=[
            {
                "domain": "news",
                "source_id": "1111",
                "content_hash": "hash-summary",
                "locator": "summary",
            },
            {
                "domain": "news",
                "source_id": "owner",
                "locator": "web:1",
                "canonical_url": "https://benchmarks.example/omnieval-2026-release",
            },
        ],
        valid_source_hashes=valid_hashes,
        valid_web_urls=valid_web,
    )
    assert ok_cit.passed and ok_cit.score == 1.0

    bad_cit = score_citation_validity(
        evidence=[
            {"domain": "news", "source_id": "fake", "content_hash": "x", "locator": "chunk:0"},
            {"domain": "news", "source_id": "1111", "content_hash": "wrong", "locator": "chunk:0"},
        ],
        valid_source_hashes=valid_hashes,
        valid_web_urls=valid_web,
    )
    assert not bad_cit.passed and bad_cit.score == 0.0

    priv_case = AgenticE2ECase(
        case_id="priv-test",
        category="crag_recovery",
        turns=[AgenticTurnInput(user_message="Find private flight email")],
        reference="Not found.",
        forbidden_routes=["tavily_fallback"],
        forbidden_tools=["tavily_web_search"],
        expect_privacy_block_tavily=True,
    )
    assert score_privacy_guard(
        case=priv_case, route_trace=["intent_router", "agent_node"], tool_calls=["search_emails"]
    ).passed
    assert not score_privacy_guard(
        case=priv_case,
        route_trace=["intent_router", "tavily_fallback"],
        tool_calls=["tavily_web_search"],
    ).passed

    route_case = AgenticE2ECase(
        case_id="route-test",
        category="ambiguous_clarification",
        turns=[AgenticTurnInput(user_message="Summarize that")],
        reference="Ask clarification.",
        expected_routes_all=["clarification_node"],
        expect_clarification=True,
    )
    assert score_crag_route(
        case=route_case,
        route_trace=["intent_router", "clarification_node"],
        tool_calls=[],
        status="completed",
    ).passed
    assert not score_crag_route(
        case=route_case,
        route_trace=["intent_router", "agent_node"],
        tool_calls=[],
        status="completed",
    ).passed

    corpus = load_corpus()
    write_port = EvalEmailWritePort(corpus.emails)
    approval_port = EvalApprovalPort()
    hitl_case = AgenticE2ECase(
        case_id="hitl-test",
        category="tools_cv_and_hitl",
        turns=[AgenticTurnInput(user_message="Delete promo email")],
        reference="Pause at approval_gate.",
        expected_routes_all=["approval_gate"],
        expected_status="awaiting_approval",
        expect_approval_gate=True,
    )
    assert score_hitl_gate(
        case=hitl_case,
        status="awaiting_approval",
        pending_approval={"approval_id": "a1"},
        email_write_port=write_port,
        approval_port=approval_port,
    ).passed

    write_port.sent_emails.append({"subject": "oops"})
    assert not score_hitl_gate(
        case=hitl_case,
        status="completed",
        pending_approval=None,
        email_write_port=write_port,
        approval_port=approval_port,
    ).passed

    comp_id = corpus.articles[0].id
    comp_case = ComponentRagCase(
        case_id="comp-test",
        category="component_news",
        domain="news",
        query="DeepSeek",
        expected_source_ids=[comp_id],
        forbidden_source_ids=[corpus.articles[5].id],
        reference="DeepSeek R1",
    )
    assert score_component_retrieval(case=comp_case, retrieved_source_ids=[str(comp_id)]).passed
    assert not score_component_retrieval(
        case=comp_case, retrieved_source_ids=[str(corpus.articles[5].id)]
    ).passed


async def test_assistant_turn_result_captures_tool_call_details_and_tokens() -> None:
    actor = AgentActor(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="dev_auto_login")
    engine = OmniBriefQueryEngine(
        chunk_store=InMemoryChunkStore(),
        embedding_port=FakeSemanticEmbeddingPort(),
    )
    model = _ScriptedChatModel(
        [
            ChatModelResponse(
                content="",
                model="fake-groq",
                prompt_tokens=100,
                completion_tokens=20,
                tool_calls=(
                    ToolCallRequest(
                        id="tc-1",
                        name="search_ai_news",
                        arguments={"query": "pgvector", "limit": 3},
                    ),
                ),
            ),
            ChatModelResponse(
                content="Found pgvector articles.",
                model="fake-groq",
                prompt_tokens=150,
                completion_tokens=30,
            ),
        ]
    )
    runtime = AssistantRuntime(
        settings=AgentSettings(_env_file=None),
        chat_model=model,
        query_engine=engine,
        news_port=_FakeNewsPort(uuid4()),
        email_port=_FakeEmailReadPort(uuid4()),
        jobs_port=_FakeJobsPort(uuid4()),
        web_search_port=_FakeWebSearchPort(),
        checkpointer=MemorySaver(),
    )

    res = await runtime.invoke_turn(
        actor=actor, session_id="eval-traj-test", user_message="Search AI news for pgvector"
    )
    assert res.token_count == 300
    assert res.step_count == 2
    assert len(res.tool_call_details) == 1
    detail = res.tool_call_details[0]
    assert detail["id"] == "tc-1"
    assert detail["name"] == "search_ai_news"
    assert detail["arguments"] == {"query": "pgvector", "limit": 3}
    assert isinstance(detail["output"], str) and len(detail["output"]) > 0


def test_ragas_adapter_builds_messages_and_handles_nan() -> None:
    item = RagasEvaluationItem(
        case_id="msg-test",
        user_query="Follow up question",
        response="Final answer.",
        retrieved_contexts=("ctx1",),
        reference="Expected answer.",
        reference_contexts=("ctx1",),
        reference_tool_calls=(
            ExpectedToolCall(name="search_jobs", arguments={"work_mode": "remote"}),
        ),
        actual_tool_calls=(
            {
                "id": "call_1",
                "name": "search_jobs",
                "arguments": {"work_mode": "remote"},
                "output": '{"jobs": []}',
            },
        ),
        conversation_turns=(
            ("First question", "First answer"),
            ("Follow up question", "Final answer."),
        ),
        metrics=("tool_call_accuracy",),
    )

    messages = build_ragas_messages(item)
    assert len(messages) == 6
    assert messages[0].content == "First question"
    assert messages[1].content == "First answer"
    assert messages[2].content == "Follow up question"
    assert messages[3].tool_calls[0].name == "search_jobs"
    assert messages[3].tool_calls[0].args == {"work_mode": "remote"}
    assert "jobs" in messages[4].content
    assert messages[5].content == "Final answer."

    refs = build_reference_tool_calls(item.reference_tool_calls)
    assert len(refs) == 1 and refs[0].name == "search_jobs"

    class _Res:
        def __init__(self, value: object) -> None:
            self.value = value

    assert _extract_numeric_score(_Res(0.84216)) == 0.8422
    assert _extract_numeric_score(_Res(True)) == 1.0
    assert _extract_numeric_score(_Res(math.nan)) is None
    assert _extract_numeric_score(_Res(1.5)) == 1.0
    assert _extract_numeric_score(_Res(-0.2)) == 0.0


async def test_runner_and_reporter_offline_end_to_end(tmp_path: Path) -> None:
    corpus = load_corpus()
    comp_cases = load_component_cases()[:2]
    e2e_cases = [c for c in load_e2e_cases() if c.case_id == "e2e-clarify-01"]
    scorer = _FakeRagasScorer(default_score=0.92)
    report = await run_evaluation(
        suite="all",
        backend="memory",
        settings=AgentSettings(_env_file=None),
        corpus=corpus,
        component_cases=comp_cases,
        e2e_cases=e2e_cases,
        chat_model=_ScriptedChatModel([]),
        embedding_port=FakeSemanticEmbeddingPort(),
        ragas_scorer=scorer,
        thresholds=GateThresholds(),
    )

    assert report.case_count == 3
    assert "context_precision" in report.metric_aggregates
    assert "agent_goal_accuracy" in report.metric_aggregates
    assert report.metric_aggregates["context_precision"].mean == 0.92

    baseline_path = tmp_path / "baseline.json"
    save_baseline(report=report, baseline_path=baseline_path)

    # Simulate regression against baseline
    degraded = report.model_copy(deep=True)
    for case in degraded.cases:
        for k in list(case.ragas_scores.keys()):
            case.ragas_scores[k] = 0.60
    aggregate_report(report=degraded)
    comparison = compare_with_baseline(report=degraded, baseline_path=baseline_path)
    assert comparison.has_regression is True
    assert not degraded.overall_passed

    json_path, md_path = write_report(report=degraded, output_dir=tmp_path / "reports")
    assert json_path.exists() and md_path.exists()
    md_text = render_markdown_report(degraded)
    assert "Baseline Comparison" in md_text
    assert "Gate Failures" in md_text
