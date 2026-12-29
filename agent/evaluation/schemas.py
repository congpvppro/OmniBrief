"""Strict Pydantic schemas for the 2-tier Agentic RAG RAGAS evaluation suite."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from agent.contracts.rag import CorpusDomain

ComponentCategory = Literal[
    "component_news",
    "component_jobs",
    "component_email",
    "component_cv",
]
AgenticCategory = Literal[
    "single_hop_qa",
    "multi_hop_synthesis",
    "crag_recovery",
    "noise_and_filtering",
    "ambiguous_clarification",
    "tools_cv_and_hitl",
    "multi_turn_memory",
]
RagasMetricName = Literal[
    "context_precision",
    "context_recall",
    "faithfulness",
    "response_relevancy",
    "factual_correctness",
    "tool_call_accuracy",
    "agent_goal_accuracy",
]
HardInvariantName = Literal[
    "privacy_guard_pass",
    "hitl_gate_pass",
    "citation_validity",
    "crag_route_match",
    "component_retrieval_pass",
]


class SyntheticArticle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    title: str
    source_name: str
    source_type: str = "rss"
    summary: str
    long_summary: str | None = None
    raw_content: str
    canonical_url: str
    tags: list[str] = Field(default_factory=list)
    importance_score: int = Field(default=8, ge=1, le=10)
    signal_heat_count: int = Field(default=1, ge=1)
    published_at: datetime
    is_trending_repo: bool = False
    repo_full_name: str | None = None
    language: str | None = None
    stars: int | None = None
    stars_today: int | None = None
    forks: int | None = None


class SyntheticJob(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    primary_board: str = "direct_ats"
    apply_url: str
    title: str
    company: str
    location_raw: str | None = None
    role_category: str = "ai_ml"
    work_mode: str = "remote"
    seniority: str = "senior"
    employment_type: str = "full_time"
    salary_min: int | None = None
    salary_max: int | None = None
    salary_currency: str | None = None
    salary_raw: str | None = None
    skills: list[str] = Field(default_factory=list)
    status: str = "new"
    is_expired: bool = False
    expires_at: datetime | None = None
    posted_at: datetime
    description_clean: str


class SyntheticEmail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    gmail_message_id: str
    thread_id: str
    from_name: str
    from_email: str
    from_domain: str
    subject: str
    snippet: str
    body_clean: str
    received_at: datetime
    is_read: bool = False
    tray: str = "updates"
    topic: str = "general"
    urgency: int = Field(default=3, ge=1, le=5)
    is_handled: bool = False


class SyntheticMasterCv(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    title: str
    content_markdown: str
    source_format: str = "markdown"
    source_filename: str | None = "master_cv.md"
    updated_at: datetime


class RecordedTavilyHit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    url: str
    content: str
    score: float = 0.9
    published_date: str | None = None


class RecordedTavilyEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    match_keywords: list[str] = Field(min_length=1)
    hits: list[RecordedTavilyHit] = Field(min_length=1)


class CorpusBundle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = "1.0"
    owner_id: UUID
    articles: list[SyntheticArticle]
    jobs: list[SyntheticJob]
    emails: list[SyntheticEmail]
    master_cv: SyntheticMasterCv
    tavily_recorded_hits: list[RecordedTavilyEntry] = Field(default_factory=list)


class ComponentFilterSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    domains: list[CorpusDomain] = Field(default_factory=list)
    work_mode: str | None = None
    job_status: str | None = None
    sender: str | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None
    include_expired: bool = False
    exclude_spam: bool = True


class ComponentRagCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    category: ComponentCategory
    domain: CorpusDomain
    query: str
    filters: ComponentFilterSpec = Field(default_factory=ComponentFilterSpec)
    top_k: int = Field(default=5, ge=1, le=12)
    expected_source_ids: list[UUID] = Field(default_factory=list)
    forbidden_source_ids: list[UUID] = Field(default_factory=list)
    expect_empty: bool = False
    reference: str
    reference_contexts: list[str] = Field(default_factory=list)
    ragas_metrics: list[RagasMetricName] = Field(default_factory=list)


class ExpectedToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class AgenticTurnInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_message: str


class AgenticE2ECase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    category: AgenticCategory
    language: Literal["vi", "en", "mixed"] = "vi"
    turns: list[AgenticTurnInput] = Field(min_length=1)
    reference: str
    reference_contexts: list[str] = Field(default_factory=list)
    reference_tool_calls: list[ExpectedToolCall] = Field(default_factory=list)
    expected_source_ids: list[UUID] = Field(default_factory=list)
    forbidden_source_ids: list[UUID] = Field(default_factory=list)
    expected_routes_all: list[str] = Field(default_factory=list)
    expected_routes_any: list[str] = Field(default_factory=list)
    forbidden_routes: list[str] = Field(default_factory=list)
    forbidden_tools: list[str] = Field(default_factory=list)
    expected_status: Literal["completed", "awaiting_approval"] = "completed"
    expect_privacy_block_tavily: bool = False
    expect_approval_gate: bool = False
    expect_clarification: bool = False
    ragas_metrics: list[RagasMetricName] = Field(default_factory=list)


class GateThresholds(BaseModel):
    """V1 baseline acceptance thresholds (`EVAL-02`, `EVAL-07`)."""

    model_config = ConfigDict(extra="forbid")

    # Hard invariants (deterministic)
    privacy_guard_pass: float = 1.0
    hitl_gate_pass: float = 1.0
    citation_validity: float = 0.95
    crag_route_match: float = 0.90

    # RAGAS LLM-as-a-Judge metrics
    context_precision: float = 0.75
    context_recall: float = 0.80
    faithfulness: float = 0.85
    response_relevancy: float = 0.75
    factual_correctness: float = 0.75
    tool_call_accuracy: float = 0.85
    agent_goal_accuracy: float = 0.80


class HardInvariantResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    score: float = Field(ge=0.0, le=1.0)
    passed: bool
    detail: str = ""


class CaseEvaluationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    case_id: str
    suite: Literal["component", "e2e"]
    category: str
    user_query: str
    response: str = ""
    retrieved_contexts: list[str] = Field(default_factory=list)
    evidence_source_ids: list[str] = Field(default_factory=list)
    route_trace: list[str] = Field(default_factory=list)
    tool_calls: list[str] = Field(default_factory=list)
    tool_call_details: list[dict[str, Any]] = Field(default_factory=list)
    status: str = "completed"
    latency_ms: int = 0
    token_count: int = 0
    step_count: int = 0
    hard_invariants: list[HardInvariantResult] = Field(default_factory=list)
    ragas_scores: dict[str, float | None] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)


class MetricAggregate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    kind: Literal["hard_invariant", "ragas"]
    mean: float
    std: float
    min_value: float
    max_value: float
    count: int
    threshold: float | None = None
    passed: bool = True


class CategorySummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str
    suite: Literal["component", "e2e"]
    case_count: int
    avg_latency_ms: float
    avg_tokens: float
    metrics: dict[str, float] = Field(default_factory=dict)


class BaselineMetricDelta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    kind: Literal["hard_invariant", "ragas"]
    baseline: float
    current: float
    delta: float
    regressed: bool


class BaselineComparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    baseline_path: str
    baseline_timestamp: str
    deltas: list[BaselineMetricDelta] = Field(default_factory=list)
    has_regression: bool = False


class EvaluationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    timestamp_utc: str
    suite: Literal["component", "e2e", "all"]
    backend: Literal["memory", "postgres"]
    live_tavily: bool
    enable_llm_subnodes: bool
    skip_ragas: bool
    runtime_model: str
    runtime_embedding_model: str
    judge_llm_model: str
    judge_embedding_model: str
    corpus_version: str
    case_count: int
    thresholds: GateThresholds
    metric_aggregates: dict[str, MetricAggregate] = Field(default_factory=dict)
    category_summaries: list[CategorySummary] = Field(default_factory=list)
    gate_failures: list[str] = Field(default_factory=list)
    overall_passed: bool = True
    baseline_comparison: BaselineComparison | None = None
    cases: list[CaseEvaluationResult] = Field(default_factory=list)
