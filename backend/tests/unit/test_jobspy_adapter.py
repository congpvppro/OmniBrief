"""Unit tests for the bounded JobSpy ingestion adapter using deterministic scrape fixtures."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime
from typing import Any
from uuid import uuid4

import pandas as pd
import pytest

from app.modules.jobs.adapters.jobspy_adapter import JobSpyAdapter
from app.modules.jobs.ports import JobWatchRecord


async def _public_dns_resolver(hostname: str) -> list[str]:
    if hostname in {"localhost", "internal.local"}:
        return ["127.0.0.1"]
    return ["93.184.216.34"]


def _make_watch(
    *,
    keywords: tuple[str, ...] = ("AI Engineer",),
    location: str | None = "Ho Chi Minh City",
    country: str = "Vietnam",
    include_remote: bool = True,
) -> JobWatchRecord:
    now = datetime.now(UTC)
    return JobWatchRecord(
        id=uuid4(),
        owner_id=uuid4(),
        name="AI Scout",
        keywords=keywords,
        location=location,
        country=country,
        include_remote=include_remote,
        enabled_boards=("linkedin", "indeed"),
        ats_urls=(),
        results_per_board=20,
        max_age_days=14,
        is_enabled=True,
        last_scanned_at=None,
        created_at=now,
        updated_at=now,
    )


@pytest.mark.asyncio
async def test_jobspy_adapter_fetches_dataframe_normalizes_and_validates_urls() -> None:
    recorded_calls: list[dict[str, Any]] = []

    def fake_scrape_jobs(**kwargs: Any) -> pd.DataFrame:
        recorded_calls.append(kwargs)
        if kwargs.get("is_remote"):
            return pd.DataFrame(
                [
                    {
                        "id": "li-remote-1",
                        "site": "linkedin",
                        "job_url": "https://www.linkedin.com/jobs/view/remote-llm-999/?trk=abc",
                        "job_url_direct": "https://jobs.ashbyhq.com/acme/remote-llm",
                        "title": "Remote LLM Platform Engineer",
                        "company": "Acme Global",
                        "location": "Remote",
                        "date_posted": date(2026, 12, 5),
                        "job_type": "fulltime",
                        "interval": "yearly",
                        "min_amount": 150000.0,
                        "max_amount": 190000.0,
                        "currency": "USD",
                        "is_remote": True,
                        "job_level": "Senior",
                        "job_function": "Engineering",
                        "skills": "Python, PyTorch, Kubernetes",
                        "description": "<p>Build <strong>LLM</strong> serving infrastructure.</p>",
                        "work_from_home_type": "Remote",
                    }
                ]
            )
        return pd.DataFrame(
            [
                {
                    "id": "li-vn-1",
                    "site": "linkedin",
                    "job_url": "https://vn.linkedin.com/jobs/view/ai-eng-123/",
                    "job_url_direct": float("nan"),
                    "title": "Senior AI Engineer",
                    "company": "VNG Cloud",
                    "location": "Ho Chi Minh City, Vietnam",
                    "date_posted": date(2026, 12, 6),
                    "job_type": "fulltime",
                    "interval": None,
                    "min_amount": float("nan"),
                    "max_amount": float("nan"),
                    "currency": None,
                    "is_remote": False,
                    "job_level": "Mid-Senior level",
                    "job_function": "Information Technology",
                    "skills": None,
                    "description": "Develop RAG pipelines. Lương 40 - 60 triệu.",
                    "work_from_home_type": "Hybrid",
                },
                {
                    "id": "li-unsafe-ssrf",
                    "site": "linkedin",
                    "job_url": "http://127.0.0.1:8080/internal-admin",
                    "job_url_direct": None,
                    "title": "Malicious SSRF Posting",
                    "company": "Evil Corp",
                    "location": "Unknown",
                    "description": "Should be dropped by outbound URL validation.",
                },
            ]
        )

    adapter = JobSpyAdapter(
        site_name="linkedin",
        timeout_seconds=5.0,
        proxies=["http://proxy1.example:8080"],
        scrape_fn=fake_scrape_jobs,
        host_resolver=_public_dns_resolver,
    )
    watch = _make_watch()
    result = await adapter.fetch(watch=watch, results_limit=20)

    assert result.board == "linkedin"
    assert result.error is None
    assert len(recorded_calls) == 2
    assert recorded_calls[0]["site_name"] == ["linkedin"]
    assert recorded_calls[0]["country_indeed"] == "Vietnam"
    assert recorded_calls[0]["proxies"] == ["http://proxy1.example:8080"]
    assert recorded_calls[0]["hours_old"] == 14 * 24
    assert recorded_calls[1]["is_remote"] is True

    # Unsafe 127.0.0.1 URL dropped; 2 valid candidates retained.
    assert len(result.candidates) == 2
    vn_item = next(c for c in result.candidates if c.external_id == "li-vn-1")
    remote_item = next(c for c in result.candidates if c.external_id == "li-remote-1")

    assert vn_item.apply_url == "https://vn.linkedin.com/jobs/view/ai-eng-123/"
    assert vn_item.native_work_mode == "hybrid"
    assert vn_item.native_employment_type == "full_time"
    assert "Information Technology" in vn_item.source_tags

    assert remote_item.apply_url == "https://jobs.ashbyhq.com/acme/remote-llm"
    assert remote_item.is_remote is True
    assert remote_item.salary_min_amount == 150000.0
    assert remote_item.salary_currency == "USD"
    assert "PyTorch" in remote_item.source_tags


@pytest.mark.asyncio
async def test_jobspy_adapter_enforces_timeout_without_crashing_other_boards() -> None:
    def slow_scrape(**kwargs: Any) -> pd.DataFrame:
        _ = kwargs
        time.sleep(0.3)
        return pd.DataFrame([])

    adapter = JobSpyAdapter(
        site_name="indeed",
        timeout_seconds=0.05,
        scrape_fn=slow_scrape,
        host_resolver=_public_dns_resolver,
    )
    result = await adapter.fetch(watch=_make_watch(include_remote=False), results_limit=10)

    assert result.board == "indeed"
    assert result.candidates == ()
    assert result.error is not None
    assert "timed out" in result.error.lower()
