"""Unit tests for Track 2 direct ATS adapter (`ats-scrapers` wrapper + SSRF safety)."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from ats_scrapers import get_scraper_for_url
from ats_scrapers.exceptions import CompanyNotFoundError, ScraperError
from ats_scrapers.models import (
    ATSType,
    CompensationComponent,
    Job,
    JobLocation,
    SkillRequirement,
)

from app.modules.jobs.adapters.ats_adapter import AtsJobSourceAdapter, AtsScraperProtocol
from app.modules.jobs.domain import STARTER_ATS_PRESETS
from app.modules.jobs.ports import JobWatchRecord


async def _test_host_resolver(hostname: str) -> list[str]:
    if hostname in {"localhost", "internal.local", "127.0.0.1"}:
        return ["127.0.0.1"]
    return ["93.184.216.34"]


def _make_watch(*, ats_urls: tuple[str, ...]) -> JobWatchRecord:
    now = datetime.now(UTC)
    return JobWatchRecord(
        id=uuid4(),
        owner_id=uuid4(),
        name="Direct ATS Watch",
        keywords=("AI Engineer",),
        location="Remote",
        country="Vietnam",
        include_remote=True,
        enabled_boards=("ats",),
        ats_urls=ats_urls,
        results_per_board=25,
        max_age_days=21,
        is_enabled=True,
        last_scanned_at=None,
        created_at=now,
        updated_at=now,
    )


class _FakeAtsScraper:
    def __init__(self, jobs: list[Job] | None = None, *, error: Exception | None = None) -> None:
        self._jobs = jobs or []
        self._error = error

    def fetch(self) -> list[Job]:
        if self._error is not None:
            raise self._error
        return list(self._jobs)


@pytest.mark.asyncio
async def test_ats_adapter_normalizes_multi_provider_jobs_and_tracks_completed_urls() -> None:
    now = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
    deadline = datetime(2026, 12, 31, 23, 59, tzinfo=UTC)
    gh_url = "https://boards.greenhouse.io/anthropic"
    lever_url = "https://jobs.lever.co/mistral"
    ashby_url = "https://jobs.ashbyhq.com/openai"
    workday_url = "https://acme.wd1.myworkdayjobs.com/en-US/Careers"

    jobs_by_url: dict[str, list[Job]] = {
        gh_url: [
            Job(
                url="https://boards.greenhouse.io/anthropic/jobs/101",
                apply_url="https://boards.greenhouse.io/anthropic/jobs/101#app",
                title="Research Engineer, Alignment",
                company="Anthropic",
                ats_type=ATSType.GREENHOUSE,
                ats_id="101",
                location="San Francisco, CA",
                country_iso="US",
                workplace_type="hybrid",
                employment_type="FULL_TIME",
                department="Research",
                team="Alignment",
                job_category="AI Research",
                skill_requirements=[
                    SkillRequirement(label="Python"),
                    SkillRequirement(label="PyTorch"),
                ],
                salary_currency="USD",
                salary_period="YEAR",
                salary_min=240000.0,
                salary_max=320000.0,
                salary_summary="$240k - $320k",
                description="<p>Safety research with <strong>PyTorch</strong>.</p>",
                posted_at=now,
                application_deadline=deadline,
            ),
            Job(
                url="http://127.0.0.1:9000/ssrf-job",
                title="Blocked SSRF Job",
                company="Evil",
                ats_type=ATSType.GREENHOUSE,
                ats_id="bad-1",
                description="Must be filtered out by outbound SSRF policy.",
            ),
        ],
        lever_url: [
            Job(
                url="https://jobs.lever.co/mistral/abc-123",
                title="Inference Systems Engineer",
                company="Mistral AI",
                ats_type=ATSType.LEVER,
                ats_id="abc-123",
                locations=[JobLocation(label="Paris, France", city="Paris", country_iso="FR")],
                workplace_type="remote",
                is_remote=True,
                engagement_type="permanent",
                commitment="Full-time",
                department="Engineering",
                description="Build distributed LLM serving.",
                source_created_at=now,
            ),
        ],
        ashby_url: [
            Job(
                url="https://jobs.ashbyhq.com/openai/role-1",
                title="Staff Platform Engineer",
                company="OpenAI",
                ats_type=ATSType.ASHBY,
                ats_id="role-1",
                location="Remote",
                workplace_type="remote",
                employment_type="CONTRACT",
                compensation_components=[
                    CompensationComponent(
                        kind="base_salary",
                        currency="USD",
                        period="YEAR",
                        minimum=220000.0,
                        maximum=280000.0,
                        summary="$220k - $280k",
                    )
                ],
                description="Scale inference infrastructure.",
            ),
        ],
        workday_url: [
            Job(
                url="https://acme.wd1.myworkdayjobs.com/en-US/Careers/job/Remote/ML-Eng_R1",
                title="Machine Learning Engineer",
                company="Acme",
                ats_type=ATSType.WORKDAY,
                ats_id="R1",
                location="Singapore",
                workplace_type="onsite",
                employment_type="INTERN",
                description="Workday requisition.",
            ),
        ],
    }

    def fake_factory(url: str, **kwargs: object) -> _FakeAtsScraper:
        _ = kwargs
        return _FakeAtsScraper(jobs_by_url[url])

    adapter = AtsJobSourceAdapter(
        timeout_seconds=5.0,
        scraper_factory=fake_factory,
        host_resolver=_test_host_resolver,
    )
    watch = _make_watch(ats_urls=(gh_url, lever_url, ashby_url, workday_url))

    result = await adapter.fetch(watch=watch, results_limit=25)

    assert result.board == "ats"
    assert result.error is None
    assert result.board_scan_complete is True
    assert set(result.completed_ats_urls) == {gh_url, lever_url, ashby_url, workday_url}
    assert len(result.candidates) == 4

    gh_cand = next(c for c in result.candidates if c.external_id == "101")
    assert gh_cand.ats_board_url == gh_url
    assert gh_cand.native_work_mode == "hybrid"
    assert gh_cand.native_employment_type == "full_time"
    assert gh_cand.salary_min_amount == 240000.0
    assert gh_cand.salary_currency == "USD"
    assert gh_cand.salary_interval == "YEAR"
    assert gh_cand.expires_at == deadline
    assert "Research" in gh_cand.source_tags
    assert "PyTorch" in gh_cand.source_tags
    assert "greenhouse" in gh_cand.source_tags

    lever_cand = next(c for c in result.candidates if c.external_id == "abc-123")
    assert lever_cand.location_raw == "Paris, France"
    assert lever_cand.country == "FR"
    assert lever_cand.native_work_mode == "remote"
    assert lever_cand.native_employment_type == "full_time"

    ashby_cand = next(c for c in result.candidates if c.external_id == "role-1")
    assert ashby_cand.salary_min_amount == 220000.0
    assert ashby_cand.salary_max_amount == 280000.0
    assert ashby_cand.native_employment_type == "contract"

    wd_cand = next(c for c in result.candidates if c.external_id == "R1")
    assert wd_cand.native_work_mode == "onsite"
    assert wd_cand.native_employment_type == "internship"


@pytest.mark.asyncio
async def test_ats_adapter_isolates_ssrf_errors_timeouts_and_scraper_failures() -> None:
    healthy_url = "https://boards.greenhouse.io/anthropic"
    ssrf_url = "http://127.0.0.1:8080/internal"
    missing_url = "https://jobs.lever.co/nonexistent"
    slow_url = "https://jobs.ashbyhq.com/slowco"
    called_urls: list[str] = []

    class _SlowScraper:
        def fetch(self) -> list[Job]:
            time.sleep(0.3)
            return []

    def fake_factory(url: str, **kwargs: object) -> AtsScraperProtocol:
        _ = kwargs
        called_urls.append(url)
        if url == healthy_url:
            return _FakeAtsScraper(
                [
                    Job(
                        url="https://boards.greenhouse.io/anthropic/jobs/202",
                        title="Backend Engineer",
                        company="Anthropic",
                        ats_type=ATSType.GREENHOUSE,
                        ats_id="202",
                        description="Healthy ATS posting.",
                    )
                ]
            )
        if url == missing_url:
            return _FakeAtsScraper(error=CompanyNotFoundError("404 board not found"))
        if url == slow_url:
            return _SlowScraper()
        raise ScraperError(f"Unexpected URL {url}")

    adapter = AtsJobSourceAdapter(
        timeout_seconds=0.05,
        scraper_factory=fake_factory,
        host_resolver=_test_host_resolver,
    )
    watch = _make_watch(ats_urls=(ssrf_url, missing_url, slow_url, healthy_url))

    result = await adapter.fetch(watch=watch, results_limit=25)

    # SSRF URL never reached scraper_factory.
    assert ssrf_url not in called_urls
    # Healthy ATS board succeeded and was marked completed; failing boards omitted.
    assert result.completed_ats_urls == (healthy_url,)
    assert result.board_scan_complete is True
    assert len(result.candidates) == 1
    assert result.candidates[0].external_id == "202"
    assert result.error is not None
    assert (
        "non-public" in result.error.lower()
        or "forbidden" in result.error.lower()
        or "ssrf" in result.error.lower()
        or "internal" in result.error.lower()
    )


@pytest.mark.asyncio
async def test_ats_adapter_returns_empty_cleanly_when_no_ats_urls_configured() -> None:
    adapter = AtsJobSourceAdapter(host_resolver=_test_host_resolver)
    watch = _make_watch(ats_urls=())

    result = await adapter.fetch(watch=watch, results_limit=25)

    assert result.board == "ats"
    assert result.candidates == ()
    assert result.completed_ats_urls == ()
    assert result.board_scan_complete is False
    assert result.error is None


def test_starter_ats_presets_resolve_to_matching_scrapers() -> None:
    provider_scraper_names = {
        "greenhouse": "GreenhouseScraper",
        "lever": "LeverScraper",
        "ashby": "AshbyScraper",
        "workday": "WorkdayScraper",
        "workable": "WorkableScraper",
    }
    by_id = {preset.id: preset for preset in STARTER_ATS_PRESETS}
    assert by_id["huggingface"].provider == "workable"
    assert by_id["huggingface"].ats_url == "https://apply.workable.com/huggingface"

    for preset in STARTER_ATS_PRESETS:
        scraper = get_scraper_for_url(preset.ats_url)
        assert type(scraper).__name__ == provider_scraper_names[preset.provider]
