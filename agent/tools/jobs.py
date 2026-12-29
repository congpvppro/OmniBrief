"""Wave 1 Job Scout LangGraph tools (`search_jobs`, `get_job_detail`, `bookmark_job`)."""

from __future__ import annotations

import json
from datetime import UTC
from typing import Literal

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent.contracts.actor import AgentActor
from agent.contracts.rag import compute_content_hash
from agent.contracts.tools import JobsPort
from agent.observability.tracing import LangSmithTracer
from agent.tools.common import (
    check_actor_valid,
    error_tool_json,
    parse_uuid_or_none,
    to_evidence_dict,
    unauthorized_tool_json,
)

RoleCategoryLiteral = Literal[
    "ai_ml",
    "backend",
    "fullstack",
    "frontend",
    "data",
    "devops_cloud",
    "mobile",
    "security",
    "product_design",
    "other",
]
WorkModeLiteral = Literal["remote", "hybrid", "onsite", "unknown"]


class SearchJobsInput(BaseModel):
    """Input schema for searching Job Postings across structured facets."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(default="", max_length=300, description="Role title, company, or skill.")
    role_category: RoleCategoryLiteral | None = Field(default=None)
    work_mode: WorkModeLiteral | None = Field(default=None)
    limit: int = Field(default=10, ge=1, le=20)


class GetJobDetailInput(BaseModel):
    """Input schema for retrieving full sanitized JD by `posting_id` or `apply_url`."""

    model_config = ConfigDict(extra="forbid")

    posting_id: str | None = Field(default=None, max_length=64)
    apply_url: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _require_identifier(self) -> GetJobDetailInput:
        if not (self.posting_id and self.posting_id.strip()) and not (
            self.apply_url and self.apply_url.strip()
        ):
            raise ValueError("Provide either `posting_id` or `apply_url`.")
        return self


class BookmarkJobInput(BaseModel):
    """Input schema for bookmarking (`saved`) a Job Posting from Assistant."""

    model_config = ConfigDict(extra="forbid")

    posting_id: str = Field(min_length=1, max_length=64, description="UUID of the Job Posting.")


def build_jobs_tools(
    *,
    jobs_port: JobsPort,
    actor: AgentActor,
    tracer: LangSmithTracer | None = None,
) -> list[StructuredTool]:
    """Build actor-bound Job Scout tools (read + reversible `saved` bookmark)."""
    active_tracer = tracer or LangSmithTracer()

    async def _search_jobs(
        query: str = "",
        role_category: RoleCategoryLiteral | None = None,
        work_mode: WorkModeLiteral | None = None,
        limit: int = 10,
    ) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        async with active_tracer.trace_span(
            name="tool.search_jobs",
            run_type="tool",
            inputs={
                "tool_name": "search_jobs",
                "query": query,
                "role_category": role_category,
                "work_mode": work_mode,
                "limit": limit,
            },
            domain_hint="jobs",
        ) as span:
            try:
                items = await jobs_port.search_jobs(
                    owner_id=actor.user_id,
                    query=query.strip(),
                    role_category=role_category,
                    work_mode=work_mode,
                    limit=max(1, min(limit, 20)),
                )
            except Exception as exc:
                span.set_error(type(exc).__name__)
                return error_tool_json("Failed to search Job Postings.")

            payload = {
                "status": "ok" if items else "empty",
                "jobs": [
                    {
                        "id": str(job.id),
                        "title": job.title,
                        "company": job.company,
                        "work_mode": job.work_mode,
                        "role_category": job.role_category,
                        "seniority": job.seniority,
                        "salary_raw": job.salary_raw,
                        "location_raw": job.location_raw,
                        "skills": list(job.skills),
                        "status": job.status,
                        "is_expired": job.is_expired,
                        "apply_url": job.apply_url,
                        "posted_at": (
                            job.posted_at.astimezone(UTC).isoformat() if job.posted_at else None
                        ),
                    }
                    for job in items
                ],
                "evidence": [
                    to_evidence_dict(
                        domain="jobs",
                        source_id=str(job.id),
                        title=f"{job.title} at {job.company}",
                        locator="job:summary",
                        content_hash=compute_content_hash(
                            f"{job.title}\n{job.company}\n{job.work_mode}\n{job.status}"
                        ),
                        canonical_url=job.apply_url,
                        score=0.85,
                        excerpt=(
                            f"{job.title} ({job.work_mode}, "
                            f"{job.salary_raw or 'salary undisclosed'})"
                        ),
                        published_at=(
                            job.posted_at.astimezone(UTC).isoformat() if job.posted_at else None
                        ),
                    )
                    for job in items
                ],
            }
            span.set_outputs({"status": payload["status"], "hit_count": len(items)})
            return json.dumps(payload, ensure_ascii=False)

    async def _get_job_detail(
        posting_id: str | None = None,
        apply_url: str | None = None,
    ) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        parsed_id = parse_uuid_or_none(posting_id) if posting_id else None
        if posting_id and parsed_id is None:
            return error_tool_json("Invalid Job Posting UUID.")

        async with active_tracer.trace_span(
            name="tool.get_job_detail",
            run_type="tool",
            inputs={
                "tool_name": "get_job_detail",
                "source_id": str(parsed_id) if parsed_id else None,
                "canonical_url": apply_url,
            },
            domain_hint="jobs",
        ) as span:
            try:
                if parsed_id is not None:
                    job = await jobs_port.get_job_detail(
                        owner_id=actor.user_id, posting_id=parsed_id
                    )
                else:
                    job = await jobs_port.get_job_by_url(
                        owner_id=actor.user_id, apply_url=(apply_url or "").strip()
                    )
            except Exception as exc:
                span.set_error(type(exc).__name__)
                return error_tool_json("Failed to load Job Posting detail.")

            if job is None:
                span.set_outputs({"status": "empty"})
                return json.dumps({"status": "empty", "job": None, "evidence": []})

            content_hash = compute_content_hash(f"{job.title}\n{job.description_clean}")
            payload = {
                "status": "ok",
                "job": {
                    "id": str(job.id),
                    "title": job.title,
                    "company": job.company,
                    "work_mode": job.work_mode,
                    "role_category": job.role_category,
                    "seniority": job.seniority,
                    "salary_raw": job.salary_raw,
                    "skills": list(job.skills),
                    "status": job.status,
                    "is_expired": job.is_expired,
                    "apply_url": job.apply_url,
                    "description_clean": job.description_clean[:6000],
                },
                "evidence": [
                    to_evidence_dict(
                        domain="jobs",
                        source_id=str(job.id),
                        title=f"{job.title} at {job.company}",
                        locator="job:detail",
                        content_hash=content_hash,
                        canonical_url=job.apply_url,
                        score=0.9,
                        excerpt=job.description_clean[:600] or job.title,
                        published_at=(
                            job.posted_at.astimezone(UTC).isoformat() if job.posted_at else None
                        ),
                    )
                ],
            }
            span.set_outputs({"status": "ok", "source_id": str(job.id)})
            return json.dumps(payload, ensure_ascii=False)

    async def _bookmark_job(posting_id: str) -> str:
        if not check_actor_valid(actor):
            return unauthorized_tool_json()
        parsed_id = parse_uuid_or_none(posting_id)
        if parsed_id is None:
            return error_tool_json("Invalid Job Posting UUID.")

        async with active_tracer.trace_span(
            name="tool.bookmark_job",
            run_type="tool",
            inputs={"tool_name": "bookmark_job", "source_id": str(parsed_id)},
            domain_hint="jobs",
        ) as span:
            try:
                updated = await jobs_port.bookmark_job(owner_id=actor.user_id, posting_id=parsed_id)
            except LookupError:
                span.set_outputs({"status": "empty"})
                return json.dumps({"status": "empty", "error_message": "Job Posting not found."})
            except Exception as exc:
                span.set_error(type(exc).__name__)
                return error_tool_json("Failed to bookmark Job Posting.")

            payload = {
                "status": "ok",
                "job": {
                    "id": str(updated.id),
                    "title": updated.title,
                    "company": updated.company,
                    "status": updated.status,
                    "apply_url": updated.apply_url,
                },
                "evidence": [
                    to_evidence_dict(
                        domain="jobs",
                        source_id=str(updated.id),
                        title=f"{updated.title} at {updated.company}",
                        locator="job:saved",
                        content_hash=compute_content_hash(f"{updated.id}:{updated.status}"),
                        canonical_url=updated.apply_url,
                        score=1.0,
                        excerpt=f"Saved Job Posting `{updated.title}` (`status={updated.status}`).",
                    )
                ],
            }
            span.set_outputs({"status": "ok", "source_id": str(updated.id)})
            return json.dumps(payload, ensure_ascii=False)

    return [
        StructuredTool.from_function(
            coroutine=_search_jobs,
            name="search_jobs",
            description=(
                "Filter and list Job Postings by keyword, Role Category, or Work Mode. "
                "Returns summary metadata (`id` to pass as `posting_id`, title, company, "
                "Work Mode, salary, skills) only — automatically chain `get_job_detail` when "
                "full JD requirements are needed, or use to resolve `posting_id` for CV tools."
            ),
            args_schema=SearchJobsInput,
            metadata={"risk_level": "read"},
        ),
        StructuredTool.from_function(
            coroutine=_get_job_detail,
            name="get_job_detail",
            description=(
                "Get full Job Posting description and details by `posting_id` or `apply_url`."
            ),
            args_schema=GetJobDetailInput,
            metadata={"risk_level": "read"},
        ),
        StructuredTool.from_function(
            coroutine=_bookmark_job,
            name="bookmark_job",
            description="Save (`saved`) a Job Posting for the Owner.",
            args_schema=BookmarkJobInput,
            metadata={"risk_level": "reversible_write"},
        ),
    ]
