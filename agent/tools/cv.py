"""Wave 1 CV Match & Tailored CV tools (`analyze_cv_match`, `tailor_cv_for_job`)."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from datetime import UTC
from typing import Any, Literal, cast

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent.contracts.actor import AgentActor
from agent.contracts.rag import ChatModelPort, compute_content_hash
from agent.contracts.tools import CvPort, JobDetailItem, JobsPort, MasterCvItem, TailoredCvDiffItem
from agent.observability.tracing import LangSmithTracer
from agent.prompts.assistant import wrap_untrusted_tool_output
from agent.prompts.cv import CV_MATCH_SYSTEM_PROMPT, TAILOR_CV_SYSTEM_PROMPT
from agent.tools.common import (
    check_actor_valid,
    error_tool_json,
    parse_uuid_or_none,
    to_evidence_dict,
    unauthorized_tool_json,
)

logger = logging.getLogger("omnibrief.agent.tools.cv")

_KNOWN_SKILL_TOKENS = (
    "Python",
    "TypeScript",
    "JavaScript",
    "FastAPI",
    "Django",
    "PostgreSQL",
    "pgvector",
    "LangGraph",
    "LangChain",
    "LlamaIndex",
    "RAG",
    "LLM",
    "React",
    "Next.js",
    "Tailwind",
    "Docker",
    "Kubernetes",
    "Terraform",
    "AWS",
    "GCP",
    "SQL",
    "Redis",
    "Spark",
    "Airflow",
    "PyTorch",
    "CUDA",
    "vLLM",
    "Playwright",
)
_REQ_LINE_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+)$")
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.DOTALL)
_VALID_CHANGE_TYPES = frozenset(
    {"reworded", "reordered", "emphasized", "condensed", "added_confirmed"}
)


class _JobIdentifierInput(BaseModel):
    """Shared Job Posting lookup contract (`posting_id` or `apply_url`)."""

    model_config = ConfigDict(extra="forbid")

    posting_id: str | None = Field(default=None, max_length=64)
    apply_url: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _require_job_identifier(self) -> _JobIdentifierInput:
        if not (self.posting_id and self.posting_id.strip()) and not (
            self.apply_url and self.apply_url.strip()
        ):
            raise ValueError("Provide either `posting_id` or `apply_url`.")
        return self


class AnalyzeCvMatchInput(_JobIdentifierInput):
    """Input schema for grounded CV Match against a specific Job Posting."""


class TailorCvForJobInput(_JobIdentifierInput):
    """Input schema for generating a grounded Tailored CV Markdown + diff snapshot."""

    confirmed_facts: list[str] | None = Field(
        default=None,
        max_length=20,
        description="Additional true facts explicitly confirmed by Owner in conversation.",
    )
    focus_notes: str | None = Field(
        default="",
        max_length=600,
        description="Optional emphasis preferences (e.g., highlight backend RAG experience).",
    )


def _strip_json_fences(raw: str) -> str:
    return _JSON_FENCE_RE.sub("", raw.strip()).strip()


def _extract_jd_requirements(job: JobDetailItem) -> list[str]:
    candidates: list[str] = []
    seen_lower: set[str] = set()

    def _add(item: str) -> None:
        cleaned = re.sub(r"\s+", " ", item).strip(" .:-")
        key = cleaned.lower()
        if cleaned and len(cleaned) >= 2 and key not in seen_lower:
            seen_lower.add(key)
            candidates.append(cleaned)

    for skill in job.skills:
        _add(skill)

    jd_text = job.description_clean or ""
    for tok in _KNOWN_SKILL_TOKENS:
        if re.search(rf"(?i)\b{re.escape(tok)}\b", jd_text):
            _add(tok)

    for line in jd_text.splitlines():
        match = _REQ_LINE_RE.match(line)
        if match:
            _add(match.group(1)[:140])

    if not candidates and job.title.strip():
        _add(job.title.strip())
    return candidates[:12]


def _find_evidence_line(cv_lines: Sequence[str], requirement: str) -> str | None:
    req_lower = requirement.lower()
    for line in cv_lines:
        if req_lower in line.lower():
            return line.strip()[:220]

    tokens = [t for t in re.findall(r"[A-Za-z0-9+#._-]{2,}", req_lower) if len(t) >= 2]
    if len(tokens) >= 2:
        best_line: str | None = None
        best_hits = 0
        for line in cv_lines:
            low_line = line.lower()
            hits = sum(1 for tok in tokens if tok in low_line)
            if hits > best_hits:
                best_hits = hits
                best_line = line.strip()[:220]
        if best_hits >= max(2, len(tokens) // 2):
            return best_line
    return None


def _compute_deterministic_match(*, master: MasterCvItem, job: JobDetailItem) -> dict[str, Any]:
    cv_lines = [line.strip() for line in master.content_markdown.splitlines() if line.strip()]
    requirements = _extract_jd_requirements(job)
    matched: list[dict[str, str]] = []
    gaps: list[dict[str, str]] = []

    for req in requirements:
        evidence_line = _find_evidence_line(cv_lines, req)
        if evidence_line is not None:
            exact = req.lower() in evidence_line.lower()
            matched.append(
                {
                    "requirement": req,
                    "cv_evidence": evidence_line,
                    "match_strength": "strong" if exact else "partial",
                }
            )
        else:
            gaps.append(
                {
                    "requirement": req,
                    "reason": "Not evidenced in Master CV.",
                    "suggestion": (
                        f"Add verified experience with `{req}` only if you have actually used it."
                    ),
                }
            )

    total = max(1, len(requirements))
    weighted_hits = sum(1.0 if item["match_strength"] == "strong" else 0.6 for item in matched)
    score = max(0, min(100, round((weighted_hits / total) * 100)))
    return {
        "overall_score": score,
        "matched_requirements": matched,
        "gaps": gaps,
    }


async def _refine_match_with_llm(
    *,
    llm: ChatModelPort | None,
    master: MasterCvItem,
    job: JobDetailItem,
    baseline: dict[str, Any],
) -> tuple[dict[str, Any], str, str | None]:
    if llm is None or not llm.is_configured:
        return baseline, "deterministic", None
    prompt_payload = json.dumps(
        {
            "job": {
                "title": job.title,
                "company": job.company,
                "skills": list(job.skills),
                "description": job.description_clean[:4000],
            },
            "master_cv": master.content_markdown[:8000],
        },
        ensure_ascii=False,
    )
    try:
        resp = await llm.complete(
            messages=[
                {"role": "system", "content": CV_MATCH_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": wrap_untrusted_tool_output(
                        tool_name="cv_match_context",
                        payload_json=prompt_payload,
                    ),
                },
            ],
            temperature=0.0,
        )
        parsed = json.loads(_strip_json_fences(resp.content))
    except Exception as exc:
        logger.warning("cv_match_llm_fallback", extra={"error_type": type(exc).__name__})
        return baseline, "deterministic_fallback", type(exc).__name__

    if not isinstance(parsed, dict):
        logger.warning("cv_match_invalid_json_shape")
        return baseline, "deterministic_fallback", "invalid_json_shape"
    raw_matched = parsed.get("matched_requirements")
    raw_gaps = parsed.get("gaps")
    raw_score = parsed.get("overall_score")
    if not isinstance(raw_matched, list) or not isinstance(raw_gaps, list):
        logger.warning("cv_match_missing_fields")
        return baseline, "deterministic_fallback", "missing_fields"

    matched: list[dict[str, str]] = []
    for item in raw_matched:
        if isinstance(item, dict) and item.get("requirement") and item.get("cv_evidence"):
            strength = str(item.get("match_strength", "strong")).lower()
            matched.append(
                {
                    "requirement": str(item["requirement"]).strip(),
                    "cv_evidence": str(item["cv_evidence"]).strip(),
                    "match_strength": "partial" if strength == "partial" else "strong",
                }
            )
    gaps: list[dict[str, str]] = []
    for item in raw_gaps:
        if isinstance(item, dict) and item.get("requirement"):
            gaps.append(
                {
                    "requirement": str(item["requirement"]).strip(),
                    "reason": str(item.get("reason") or "Not evidenced in Master CV.").strip(),
                    "suggestion": str(
                        item.get("suggestion") or "Confirm real experience before adding."
                    ).strip(),
                }
            )
    if not matched and not gaps:
        return baseline, "deterministic_fallback", "empty_match_output"
    score = (
        max(0, min(100, int(raw_score)))
        if isinstance(raw_score, (int, float))
        else int(baseline["overall_score"])
    )
    return (
        {
            "overall_score": score,
            "matched_requirements": matched,
            "gaps": gaps,
        },
        "llm",
        None,
    )


def _build_deterministic_tailored_cv(
    *,
    master: MasterCvItem,
    job: JobDetailItem,
    match_summary: dict[str, Any],
    confirmed_facts: Sequence[str],
    focus_notes: str,
) -> tuple[str, list[TailoredCvDiffItem]]:
    matched_reqs = [
        str(item["requirement"])
        for item in match_summary.get("matched_requirements", [])
        if isinstance(item, dict) and item.get("requirement")
    ]
    gaps = [
        str(item["requirement"])
        for item in match_summary.get("gaps", [])
        if isinstance(item, dict) and item.get("requirement")
    ]
    focus_line = f" | Focus: {focus_notes.strip()}" if focus_notes.strip() else ""
    highlighted_skills = ", ".join(matched_reqs) if matched_reqs else "Core Engineering"

    lines: list[str] = [
        f"# {master.title} — Tailored for {job.title} ({job.company})",
        "",
        "## Targeted Role Summary",
        (
            f"Candidate applying for **{job.title}** at **{job.company}**, emphasizing verified "
            f"Master CV experience in **{highlighted_skills}**{focus_line}."
        ),
        "",
        "## Prioritized Relevant Evidence",
    ]
    if matched_reqs:
        for item in match_summary.get("matched_requirements", []):
            if isinstance(item, dict):
                lines.append(f"- **{item['requirement']}**: {item['cv_evidence']}")
    else:
        lines.append("- Preserved baseline Master CV background without unverified additions.")

    diffs: list[TailoredCvDiffItem] = [
        TailoredCvDiffItem(
            section="Targeted Role Summary",
            change_type="emphasized",
            before="(Original Master CV opening)",
            after=(
                f"Highlighted verified experience in {highlighted_skills} "
                f"aligned with {job.title} at {job.company}."
            ),
            rationale="Brought relevant Master CV evidence to the top without inventing skills.",
            grounded_in="master_cv",
        )
    ]

    clean_facts = [f.strip() for f in confirmed_facts if f.strip()]
    if clean_facts:
        lines.extend(["", "## Owner-Confirmed Qualifications"])
        for fact in clean_facts:
            lines.append(f"- {fact}")
        diffs.append(
            TailoredCvDiffItem(
                section="Owner-Confirmed Qualifications",
                change_type="added_confirmed",
                before="(Not listed in Master CV)",
                after="; ".join(clean_facts),
                rationale="Added facts explicitly confirmed by Owner in conversation.",
                grounded_in="owner_confirmed",
            )
        )

    lines.extend(
        [
            "",
            "## Full Verified Background (Master CV)",
            master.content_markdown,
        ]
    )
    if gaps:
        diffs.append(
            TailoredCvDiffItem(
                section="Unmatched Requirements Audit",
                change_type="reordered",
                before="Full Master CV experience order",
                after=f"Prioritized {len(matched_reqs)} matched items; {len(gaps)} gaps unadded.",
                rationale=(
                    "Preserved factual integrity by NOT fabricating unverified JD gaps: "
                    + ", ".join(gaps[:5])
                ),
                grounded_in="master_cv",
            )
        )
    return "\n".join(lines).strip(), diffs


def _has_ungrounded_gap_fabrication(
    *,
    tailored_markdown: str,
    master_markdown: str,
    confirmed_facts: Sequence[str],
    gaps: Sequence[dict[str, Any]],
) -> str | None:
    """Return any missing gap keyword introduced in Tailored CV without Master/Owner grounding."""
    grounded_corpus = "\n".join([master_markdown, *confirmed_facts])
    for item in gaps:
        req = str(item.get("requirement") or "").strip()
        if not req or len(req) > 40:
            continue
        pattern = re.compile(rf"(?i)(?<![A-Za-z0-9]){re.escape(req)}(?![A-Za-z0-9])")
        if pattern.search(tailored_markdown) and not pattern.search(grounded_corpus):
            return req
    return None


async def _tailor_with_llm(
    *,
    llm: ChatModelPort | None,
    master: MasterCvItem,
    job: JobDetailItem,
    match_summary: dict[str, Any],
    confirmed_facts: Sequence[str],
    focus_notes: str,
) -> tuple[str, list[TailoredCvDiffItem], str, str | None]:
    det_md, det_diffs = _build_deterministic_tailored_cv(
        master=master,
        job=job,
        match_summary=match_summary,
        confirmed_facts=confirmed_facts,
        focus_notes=focus_notes,
    )
    if llm is None or not llm.is_configured:
        return det_md, det_diffs, "deterministic", None

    prompt_payload = json.dumps(
        {
            "job": {
                "title": job.title,
                "company": job.company,
                "skills": list(job.skills),
                "description": job.description_clean[:3500],
            },
            "master_cv": master.content_markdown[:7500],
            "match_summary": match_summary,
            "confirmed_facts": list(confirmed_facts),
            "focus_notes": focus_notes,
        },
        ensure_ascii=False,
    )
    try:
        resp = await llm.complete(
            messages=[
                {"role": "system", "content": TAILOR_CV_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": wrap_untrusted_tool_output(
                        tool_name="tailor_cv_context",
                        payload_json=prompt_payload,
                    ),
                },
            ],
            temperature=0.1,
        )
        parsed = json.loads(_strip_json_fences(resp.content))
    except Exception as exc:
        logger.warning("tailor_cv_llm_fallback", extra={"error_type": type(exc).__name__})
        return det_md, det_diffs, "deterministic_fallback", type(exc).__name__

    if not isinstance(parsed, dict):
        logger.warning("tailor_cv_invalid_json_shape")
        return det_md, det_diffs, "deterministic_fallback", "invalid_json_shape"
    md = parsed.get("tailored_markdown")
    raw_diffs = parsed.get("diffs")
    if not isinstance(md, str) or not md.strip() or not isinstance(raw_diffs, list):
        logger.warning("tailor_cv_missing_fields")
        return det_md, det_diffs, "deterministic_fallback", "missing_fields"

    fabricated_skill = _has_ungrounded_gap_fabrication(
        tailored_markdown=md,
        master_markdown=master.content_markdown,
        confirmed_facts=confirmed_facts,
        gaps=match_summary.get("gaps", []),
    )
    if fabricated_skill is not None:
        logger.warning(
            "tailor_cv_ungrounded_llm_rejected",
            extra={"fabricated_requirement": fabricated_skill},
        )
        return det_md, det_diffs, "deterministic_fallback", "ungrounded_llm_claim"

    diffs: list[TailoredCvDiffItem] = []
    for item in raw_diffs:
        if not isinstance(item, dict):
            continue
        raw_change = str(item.get("change_type", "reworded")).strip().lower()
        change_type = cast(
            Literal["reworded", "reordered", "emphasized", "condensed", "added_confirmed"],
            raw_change if raw_change in _VALID_CHANGE_TYPES else "reworded",
        )
        raw_grounded = str(item.get("grounded_in", "master_cv")).strip().lower()
        grounded_in: Literal["master_cv", "owner_confirmed"] = (
            "owner_confirmed" if raw_grounded == "owner_confirmed" else "master_cv"
        )
        diffs.append(
            TailoredCvDiffItem(
                section=str(item.get("section") or "General").strip(),
                change_type=change_type,
                before=str(item.get("before") or ""),
                after=str(item.get("after") or ""),
                rationale=str(item.get("rationale") or "Aligned framing to target JD.").strip(),
                grounded_in=grounded_in,
            )
        )
    return md.strip(), diffs or det_diffs, "llm", None


async def _resolve_job(
    *,
    jobs_port: JobsPort,
    actor: AgentActor,
    posting_id: str | None,
    apply_url: str | None,
) -> tuple[JobDetailItem | None, str | None]:
    parsed_id = parse_uuid_or_none(posting_id) if posting_id else None
    if posting_id and parsed_id is None:
        return None, "Invalid Job Posting UUID."
    if parsed_id is not None:
        job = await jobs_port.get_job_detail(owner_id=actor.user_id, posting_id=parsed_id)
    else:
        job = await jobs_port.get_job_by_url(
            owner_id=actor.user_id, apply_url=(apply_url or "").strip()
        )
    return job, None


async def _load_master_and_job(
    *,
    cv_port: CvPort,
    jobs_port: JobsPort,
    actor: AgentActor,
    posting_id: str | None,
    apply_url: str | None,
    span: Any,
    empty_payload: dict[str, Any],
) -> tuple[MasterCvItem | None, JobDetailItem | None, str | None]:
    try:
        master = await cv_port.get_master_cv(owner_id=actor.user_id)
    except Exception as exc:
        span.set_error(type(exc).__name__)
        return None, None, error_tool_json("Failed to load Master CV.")

    if master is None:
        span.set_outputs({"status": "missing_master_cv"})
        return (
            None,
            None,
            json.dumps(
                {
                    "status": "missing_master_cv",
                    "error_message": (
                        "Chưa có Master CV. Hãy tải PDF hoặc lưu Markdown Master CV trong "
                        "tab CV Studio trước."
                    ),
                    "evidence": [],
                },
                ensure_ascii=False,
            ),
        )

    try:
        job, id_err = await _resolve_job(
            jobs_port=jobs_port,
            actor=actor,
            posting_id=posting_id,
            apply_url=apply_url,
        )
    except Exception as exc:
        span.set_error(type(exc).__name__)
        return None, None, error_tool_json("Failed to load target Job Posting.")

    if id_err is not None:
        return None, None, error_tool_json(id_err)
    if job is None:
        span.set_outputs({"status": "empty"})
        return None, None, json.dumps(empty_payload, ensure_ascii=False)
    return master, job, None


def build_cv_tools(
    *,
    cv_port: CvPort,
    jobs_port: JobsPort,
    actor: AgentActor,
    cv_llm: ChatModelPort | None = None,
    tracer: LangSmithTracer | None = None,
) -> list[StructuredTool]:
    """Build actor-bound CV tools (`analyze_cv_match` + `tailor_cv_for_job`)."""
    active_tracer = tracer or LangSmithTracer()

    async def _analyze_cv_match(
        posting_id: str | None = None,
        apply_url: str | None = None,
    ) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        parsed_id = parse_uuid_or_none(posting_id) if posting_id else None
        if posting_id and parsed_id is None:
            return error_tool_json("Invalid Job Posting UUID.")

        async with active_tracer.trace_span(
            name="tool.analyze_cv_match",
            run_type="tool",
            inputs={
                "tool_name": "analyze_cv_match",
                "job_posting_id": str(parsed_id) if parsed_id else None,
                "canonical_url": apply_url,
            },
            domain_hint="cv",
        ) as span:
            master, job, early_err = await _load_master_and_job(
                cv_port=cv_port,
                jobs_port=jobs_port,
                actor=actor,
                posting_id=posting_id,
                apply_url=apply_url,
                span=span,
                empty_payload={"status": "empty", "match": None, "evidence": []},
            )
            if early_err is not None or master is None or job is None:
                return early_err or error_tool_json("Missing CV or Job context.")

            baseline = _compute_deterministic_match(master=master, job=job)
            match_summary, generation_mode, degraded_reason = await _refine_match_with_llm(
                llm=cv_llm, master=master, job=job, baseline=baseline
            )

            job_hash = compute_content_hash(f"{job.title}\n{job.description_clean}")
            evidence = [
                to_evidence_dict(
                    domain="cv",
                    source_id=str(master.id),
                    title=master.title,
                    locator="cv:master",
                    content_hash=master.content_hash,
                    canonical_url=None,
                    score=1.0,
                    excerpt=(
                        f"Master CV (version {master.content_hash[:8]}) evaluated against "
                        f"{job.title} at {job.company}."
                    ),
                    published_at=master.updated_at.astimezone(UTC).isoformat(),
                ),
                to_evidence_dict(
                    domain="jobs",
                    source_id=str(job.id),
                    title=f"{job.title} at {job.company}",
                    locator="job:detail",
                    content_hash=job_hash,
                    canonical_url=job.apply_url,
                    score=0.95,
                    excerpt=f"{job.title} ({job.work_mode}) — skills: {', '.join(job.skills[:6])}",
                    published_at=(
                        job.posted_at.astimezone(UTC).isoformat() if job.posted_at else None
                    ),
                ),
            ]
            payload = {
                "status": "ok",
                "generation_mode": generation_mode,
                "degraded_reason": degraded_reason,
                "job": {
                    "id": str(job.id),
                    "title": job.title,
                    "company": job.company,
                    "apply_url": job.apply_url,
                },
                "master_cv_hash": master.content_hash,
                "master_cv_readonly": True,
                "match": match_summary,
                "evidence": evidence,
            }
            span.set_outputs(
                {
                    "status": "ok",
                    "source_id": str(master.id),
                    "job_posting_id": str(job.id),
                    "master_cv_hash": master.content_hash,
                    "overall_score": match_summary["overall_score"],
                    "matched_count": len(match_summary["matched_requirements"]),
                    "gap_count": len(match_summary["gaps"]),
                }
            )
            return json.dumps(payload, ensure_ascii=False)

    async def _tailor_cv_for_job(
        posting_id: str | None = None,
        apply_url: str | None = None,
        confirmed_facts: list[str] | None = None,
        focus_notes: str | None = "",
    ) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        parsed_id = parse_uuid_or_none(posting_id) if posting_id else None
        if posting_id and parsed_id is None:
            return error_tool_json("Invalid Job Posting UUID.")

        clean_facts = [str(f).strip() for f in (confirmed_facts or []) if str(f).strip()][:20]
        async with active_tracer.trace_span(
            name="tool.tailor_cv_for_job",
            run_type="tool",
            inputs={
                "tool_name": "tailor_cv_for_job",
                "job_posting_id": str(parsed_id) if parsed_id else None,
                "canonical_url": apply_url,
                "confirmed_fact_count": len(clean_facts),
            },
            domain_hint="cv",
        ) as span:
            master, job, early_err = await _load_master_and_job(
                cv_port=cv_port,
                jobs_port=jobs_port,
                actor=actor,
                posting_id=posting_id,
                apply_url=apply_url,
                span=span,
                empty_payload={"status": "empty", "tailored_cv": None, "evidence": []},
            )
            if early_err is not None or master is None or job is None:
                return early_err or error_tool_json("Missing CV or Job context.")

            baseline = _compute_deterministic_match(master=master, job=job)
            match_summary, _, match_degraded = await _refine_match_with_llm(
                llm=cv_llm, master=master, job=job, baseline=baseline
            )
            tailored_markdown, diffs, generation_mode, tailor_degraded = await _tailor_with_llm(
                llm=cv_llm,
                master=master,
                job=job,
                match_summary=match_summary,
                confirmed_facts=clean_facts,
                focus_notes=focus_notes or "",
            )
            degraded_reason = tailor_degraded or match_degraded

            try:
                saved = await cv_port.save_tailored_cv(
                    owner_id=actor.user_id,
                    job_posting_id=job.id,
                    job_title=job.title,
                    company=job.company,
                    tailored_markdown=tailored_markdown,
                    diffs=diffs,
                    match_summary=match_summary,
                    confirmed_facts=clean_facts,
                )
            except Exception as exc:
                span.set_error(type(exc).__name__)
                return error_tool_json("Failed to persist Tailored CV.")

            job_hash = compute_content_hash(f"{job.title}\n{job.description_clean}")
            evidence = [
                to_evidence_dict(
                    domain="cv",
                    source_id=str(saved.id),
                    title=f"Tailored CV — {job.title} ({job.company})",
                    locator="cv:tailored",
                    content_hash=saved.master_cv_hash,
                    canonical_url=None,
                    score=1.0,
                    excerpt=(
                        f"Tailored CV ({len(saved.diffs)} grounded changes) from Master CV "
                        f"{saved.master_cv_hash[:8]}."
                    ),
                ),
                to_evidence_dict(
                    domain="jobs",
                    source_id=str(job.id),
                    title=f"{job.title} at {job.company}",
                    locator="job:detail",
                    content_hash=job_hash,
                    canonical_url=job.apply_url,
                    score=0.95,
                    excerpt=f"Target role: {job.title} at {job.company}.",
                ),
            ]
            payload = {
                "status": "ok",
                "generation_mode": generation_mode,
                "degraded_reason": degraded_reason,
                "master_cv_readonly": True,
                "tailored_cv": {
                    "id": str(saved.id),
                    "job_posting_id": str(saved.job_posting_id),
                    "master_cv_hash": saved.master_cv_hash,
                    "job_title": saved.job_title,
                    "company": saved.company,
                    "match_summary": saved.match_summary,
                    "diffs": [
                        {
                            "section": d.section,
                            "change_type": d.change_type,
                            "before": d.before,
                            "after": d.after,
                            "rationale": d.rationale,
                            "grounded_in": d.grounded_in,
                        }
                        for d in saved.diffs
                    ],
                    "tailored_markdown": saved.tailored_markdown,
                },
                "evidence": evidence,
            }
            span.set_outputs(
                {
                    "status": "ok",
                    "source_id": str(saved.id),
                    "job_posting_id": str(job.id),
                    "master_cv_hash": saved.master_cv_hash,
                    "diff_count": len(saved.diffs),
                    "overall_score": match_summary["overall_score"],
                }
            )
            return json.dumps(payload, ensure_ascii=False)

    return [
        StructuredTool.from_function(
            coroutine=_analyze_cv_match,
            name="analyze_cv_match",
            description=(
                "Read-only CV Match: compare Master CV against a Job Posting (`posting_id` or "
                "`apply_url`), returning grounded evidence matches and missing gaps."
            ),
            args_schema=AnalyzeCvMatchInput,
            metadata={"risk_level": "read"},
        ),
        StructuredTool.from_function(
            coroutine=_tailor_cv_for_job,
            name="tailor_cv_for_job",
            description=(
                "Generate a Job-specific Tailored CV Markdown + structured diff list without "
                "modifying Master CV and without fabricating unverified experience."
            ),
            args_schema=TailorCvForJobInput,
            metadata={"risk_level": "reversible_write"},
        ),
    ]
