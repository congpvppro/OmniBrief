"""Unit tests for Phase 4 JobsPublicFacade contract, DTO immutability, and JobEnricher seam."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.bootstrap import build_container
from app.core.actor import ActorContext
from app.modules.jobs.errors import JobPostingNotFoundError
from app.modules.jobs.ports import NoOpJobEnricher, RawJobCandidate, UpsertJobPostingData
from app.modules.jobs.public import (
    JobPostingDetailDTO,
    JobPostingSummaryDTO,
    JobsPublicFacade,
)
from app.modules.jobs.service import JobsService, JobsSyncConfig
from tests.conftest import (
    FakeDatabaseHealthChecker,
    FakeJobSourceAdapter,
    InMemoryEmailRepository,
    InMemoryJobRepository,
    InMemoryNewsRepository,
    make_test_email_settings,
    make_test_embedding_settings,
    make_test_gmail_oauth_settings,
    make_test_jev_settings,
    make_test_llm_settings,
    make_test_settings,
)


class _RecordingJobEnricher:
    def __init__(self) -> None:
        self.seen_titles: list[str] = []

    async def enrich(self, posting: UpsertJobPostingData) -> UpsertJobPostingData:
        self.seen_titles.append(posting.title)
        return replace(
            posting,
            labels=(*posting.labels, "phase4_enriched"),
            skills=(*posting.skills, "AgenticAI"),
            raw_metadata_json={**posting.raw_metadata_json, "match_score": 0.94},
        )


@pytest.mark.asyncio
async def test_jobs_facade_enforces_actor_isolation_bounds_and_immutability() -> None:
    repo = InMemoryJobRepository()
    now = datetime.now(UTC)
    candidates = [
        RawJobCandidate(
            board="linkedin",
            external_id=f"li-{idx}",
            apply_url=f"https://vn.linkedin.com/jobs/view/facade-{idx}",
            title=f"AI Engineer #{idx}" if idx % 2 == 0 else f"Backend Engineer #{idx}",
            company="OmniCorp",
            location_raw="Remote" if idx % 2 == 0 else "Ho Chi Minh City",
            country="Vietnam",
            description_raw="<script>alert(1)</script><p>Build resilient systems.</p>",
            posted_at=now,
            is_remote=idx % 2 == 0,
            source_tags=("Python",),
        )
        for idx in range(5)
    ]
    service = JobsService(
        repository=repo,
        adapters={"linkedin": FakeJobSourceAdapter(board_name="linkedin", candidates=candidates)},
        sync_config=JobsSyncConfig(results_per_board=25, max_age_days=21, dedup_window_days=30),
    )
    facade = JobsPublicFacade(service)

    owner = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")
    other = ActorContext(user_id=uuid4(), email="other@omnibrief.local", auth_mode="cookie")

    await service.create_watch(
        actor=owner,
        name="Facade Watch",
        keywords=["Engineer"],
        enabled_boards=["linkedin"],
    )
    await service.trigger_sync(actor=owner, background=False)

    # Bounded limit: 0 -> 1, > 100 -> clamped cleanly.
    bounded_one = await facade.search_jobs(actor=owner, limit=0)
    assert len(bounded_one) == 1
    assert isinstance(bounded_one[0], JobPostingSummaryDTO)

    # Filter by role_category, work_mode, and query.
    ai_remote = await facade.search_jobs(
        actor=owner,
        query="AI Engineer",
        role_category="ai_ml",
        work_mode="remote",
        limit=500,
    )
    assert len(ai_remote) == 3
    summary = ai_remote[0]

    # Frozen DTO immutability.
    with pytest.raises(FrozenInstanceError):
        summary.title = "Mutated"  # type: ignore[misc]

    # Cross-owner isolation on search_jobs, get_job_detail, and bookmark_job.
    assert await facade.search_jobs(actor=other, query="AI Engineer", limit=10) == []
    assert await facade.get_job_detail(actor=other, posting_id=summary.id) is None
    with pytest.raises(JobPostingNotFoundError):
        await facade.bookmark_job(actor=other, posting_id=summary.id)

    # Owned get_job_detail returns sanitized JobPostingDetailDTO.
    detail = await facade.get_job_detail(actor=owner, posting_id=summary.id)
    assert isinstance(detail, JobPostingDetailDTO)
    assert "alert(1)" not in detail.description_clean
    assert "Build resilient systems." in detail.description_clean
    assert len(detail.seen_sources) == 1
    with pytest.raises(FrozenInstanceError):
        detail.description_clean = "Mutated"  # type: ignore[misc]

    # Owned bookmark_job transitions posting status to `saved`.
    bookmarked = await facade.bookmark_job(actor=owner, posting_id=summary.id)
    assert bookmarked.status == "saved"
    updated_detail = await facade.get_job_detail(actor=owner, posting_id=summary.id)
    assert updated_detail is not None
    assert updated_detail.status == "saved"

    # Unknown posting returns None on get_job_detail and 404 error on bookmark_job.
    missing_id = uuid4()
    assert await facade.get_job_detail(actor=owner, posting_id=missing_id) is None
    with pytest.raises(JobPostingNotFoundError):
        await facade.bookmark_job(actor=owner, posting_id=missing_id)


@pytest.mark.asyncio
async def test_jobs_facade_does_not_swallow_unexpected_repository_errors() -> None:
    class _FailingRepo(InMemoryJobRepository):
        async def get_job_posting(self, *, owner_id: object, posting_id: object) -> None:
            _ = (owner_id, posting_id)
            raise RuntimeError("database connection lost")

    service = JobsService(repository=_FailingRepo(), adapters={})
    facade = JobsPublicFacade(service)
    owner = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")

    with pytest.raises(RuntimeError, match="database connection lost"):
        await facade.get_job_detail(actor=owner, posting_id=uuid4())


@pytest.mark.asyncio
async def test_noop_and_pluggable_job_enricher_and_container_facade_wiring() -> None:
    now = datetime.now(UTC)
    sample_upsert = UpsertJobPostingData(
        primary_board="linkedin",
        external_id="x1",
        apply_url="https://vn.linkedin.com/jobs/view/x1",
        canonical_url_hash="h1",
        dedup_fingerprint="f1",
        title="ML Engineer",
        company="Acme",
        company_normalized="acme",
        location_raw="Remote",
        country="Vietnam",
        city=None,
        role_category="ai_ml",
        work_mode="remote",
        seniority="mid",
        employment_type="full_time",
        salary_min=None,
        salary_max=None,
        salary_currency=None,
        salary_interval=None,
        salary_raw=None,
        source_tags=("PyTorch",),
        labels=("ai_ml",),
        skills=("PyTorch",),
        description_clean="Train models.",
        seen_sources=({"board": "linkedin"},),
        raw_metadata_json={},
        expires_at=None,
        posted_at=now,
        fetched_at=now,
    )
    noop = NoOpJobEnricher()
    assert await noop.enrich(sample_upsert) is sample_upsert

    enricher = _RecordingJobEnricher()
    container = build_container(
        settings=make_test_settings(),
        llm_settings=make_test_llm_settings(api_key=None),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(api_key=None),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        news_fetchers={},
        email_repository=InMemoryEmailRepository(),
        job_repository=InMemoryJobRepository(),
        job_adapters={
            "linkedin": FakeJobSourceAdapter(
                board_name="linkedin",
                candidates=[
                    RawJobCandidate(
                        board="linkedin",
                        external_id="enr-1",
                        apply_url="https://vn.linkedin.com/jobs/view/enr-1",
                        title="Staff LLM Engineer",
                        company="OmniAI",
                        location_raw="Ho Chi Minh City",
                        country="Vietnam",
                        description_raw="<p>Build multi-agent tools.</p>",
                        posted_at=now,
                    )
                ],
            )
        },
        job_enricher=enricher,
    )

    owner = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")
    await container.jobs_service.create_watch(
        actor=owner,
        name="Enricher Watch",
        keywords=["LLM"],
        enabled_boards=["linkedin"],
    )
    await container.jobs_service.trigger_sync(actor=owner, background=False)

    assert enricher.seen_titles == ["Staff LLM Engineer"]
    assert container.jobs_facade is not None
    found = await container.jobs_facade.search_jobs(actor=owner, query="Staff LLM", limit=5)
    assert len(found) == 1
    assert "phase4_enriched" in found[0].labels
    assert "AgenticAI" in found[0].skills

    if container.http_client is not None:
        await container.http_client.aclose()
