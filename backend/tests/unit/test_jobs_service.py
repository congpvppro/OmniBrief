"""Unit tests for JobsService, scan locking, SSRF check, and JobsPublicFacade."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from app.core.actor import ActorContext
from app.infrastructure.http_safety import UnsafeOutboundUrlError
from app.modules.jobs.errors import (
    InvalidJobWatchConfigError,
    JobWatchNotFoundError,
    UnsafeJobWatchUrlError,
)
from app.modules.jobs.ports import RawJobCandidate
from app.modules.jobs.public import JobsPublicFacade
from app.modules.jobs.service import JobsService, JobsSyncConfig
from tests.conftest import FakeJobSourceAdapter, InMemoryJobRepository


async def _reject_internal_url(url: str) -> str:
    if "127.0.0.1" in url or "localhost" in url:
        raise UnsafeOutboundUrlError("Internal URL rejected")
    return url


@pytest.mark.asyncio
async def test_jobs_service_onboarding_per_board_isolation_and_dedup() -> None:
    repo = InMemoryJobRepository()
    now = datetime.now(UTC)

    linkedin_adapter = FakeJobSourceAdapter(
        board_name="linkedin",
        candidates=[
            RawJobCandidate(
                board="linkedin",
                external_id="li-1",
                apply_url="https://vn.linkedin.com/jobs/view/ai-eng-1",
                title="AI Engineer",
                company="VNG Corp",
                location_raw="TP.HCM",
                country="Vietnam",
                description_raw="<script>alert(1)</script><p>Build RAG. Lương 35 - 50 triệu.</p>",
                posted_at=now,
                source_tags=("Python", "RAG"),
            ),
        ],
    )
    indeed_adapter = FakeJobSourceAdapter(
        board_name="indeed",
        error="Indeed rate-limited (429)",
    )

    service = JobsService(
        repository=repo,
        adapters={"linkedin": linkedin_adapter, "indeed": indeed_adapter},
        sync_config=JobsSyncConfig(results_per_board=20, max_age_days=21, dedup_window_days=30),
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")

    watches, sync_result = await service.onboard_watches(
        actor=actor,
        roles=["ai_ml", "backend"],
        work_modes=["remote", "hybrid"],
        cities=["Ho Chi Minh City"],
        include_starter_ats=True,
        background=False,
    )
    assert len(watches) == 1
    assert len(watches[0].ats_urls) >= 3
    assert sync_result.already_running is False
    assert sync_result.run.status == "partial"
    assert sync_result.run.boards_total == 2
    assert sync_result.run.boards_completed == 1
    assert sync_result.run.fetched_count == 1
    assert sync_result.run.inserted_count == 1

    # Verify Owner scoping: another actor cannot see watches or postings.
    other_actor = ActorContext(user_id=uuid4(), email="other@omnibrief.local", auth_mode="cookie")
    assert await service.list_watches(actor=other_actor) == []
    other_items, other_total = await service.list_postings(actor=other_actor)
    assert other_items == []
    assert other_total == 0

    # Verify JobsPublicFacade read + bookmark contracts.
    facade = JobsPublicFacade(service)
    found = await facade.search_jobs(actor=actor, query="RAG", limit=10)
    assert len(found) == 1
    assert found[0].salary_min == 35_000_000
    detail = await facade.get_job_detail(actor=actor, posting_id=found[0].id)
    assert detail is not None
    assert "alert(1)" not in detail.description_clean

    bookmarked = await facade.bookmark_job(actor=actor, posting_id=found[0].id)
    assert bookmarked.status == "saved"


@pytest.mark.asyncio
async def test_jobs_service_rejects_unsafe_ats_urls_and_invalid_onboarding() -> None:
    repo = InMemoryJobRepository()
    service = JobsService(
        repository=repo,
        adapters={},
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")

    with pytest.raises(UnsafeJobWatchUrlError):
        await service.create_watch(
            actor=actor,
            name="Bad ATS",
            keywords=["Backend"],
            location="Remote",
            country="Vietnam",
            include_remote=True,
            enabled_boards=["linkedin"],
            ats_urls=["http://127.0.0.1:9000/greenhouse"],
        )

    with pytest.raises(InvalidJobWatchConfigError):
        await service.onboard_watches(
            actor=actor,
            roles=[],
            work_modes=["remote"],
            cities=[],
            include_starter_ats=False,
        )


@pytest.mark.asyncio
async def test_jobs_service_single_run_scan_lock_returns_already_running() -> None:
    repo = InMemoryJobRepository()
    started_event = asyncio.Event()
    release_event = asyncio.Event()

    class _BlockingAdapter:
        board_name = "linkedin"

        async def fetch(self, *, watch: object, results_limit: int) -> object:
            _ = (watch, results_limit)
            started_event.set()
            await release_event.wait()
            from app.modules.jobs.ports import BoardFetchResult

            return BoardFetchResult(board="linkedin", candidates=())

    service = JobsService(
        repository=repo,
        adapters={"linkedin": _BlockingAdapter()},  # type: ignore[dict-item]
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        email="o@x",
        auth_mode="cookie",
    )
    await service.create_watch(
        actor=actor,
        name="AI Watch",
        keywords=["AI Engineer"],
        location="Remote",
        country="Vietnam",
        include_remote=True,
        enabled_boards=["linkedin"],
        ats_urls=[],
    )

    first = await service.trigger_sync(actor=actor, background=True)
    assert first.already_running is False
    assert first.run.status == "running"
    await started_event.wait()

    second = await service.trigger_sync(actor=actor, background=True)
    assert second.already_running is True
    assert second.run.id == first.run.id

    release_event.set()
    await service.shutdown()


@pytest.mark.asyncio
async def test_jobs_service_update_and_delete_watch_enforces_owner_and_ssrf() -> None:
    repo = InMemoryJobRepository()
    service = JobsService(
        repository=repo,
        adapters={},
        url_validator=_reject_internal_url,
    )
    owner = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")
    other = ActorContext(user_id=uuid4(), email="other@omnibrief.local", auth_mode="cookie")

    created = await service.create_watch(
        actor=owner,
        name="AI Vietnam",
        keywords=["AI Engineer"],
        location="Ho Chi Minh City",
        country="Vietnam",
        include_remote=True,
        enabled_boards=["linkedin", "indeed"],
        ats_urls=["https://boards.greenhouse.io/anthropic"],
    )

    # Other owner cannot update or delete.
    with pytest.raises(JobWatchNotFoundError):
        await service.update_watch(actor=other, watch_id=created.id, is_enabled=False)
    with pytest.raises(JobWatchNotFoundError):
        await service.delete_watch(actor=other, watch_id=created.id)

    # SSRF ATS URL rejected on update.
    with pytest.raises(UnsafeJobWatchUrlError):
        await service.update_watch(
            actor=owner,
            watch_id=created.id,
            ats_urls=["http://localhost:8080/admin"],
        )

    # Empty keywords + ats_urls rejected on update.
    with pytest.raises(InvalidJobWatchConfigError):
        await service.update_watch(
            actor=owner,
            watch_id=created.id,
            keywords=[],
            ats_urls=[],
        )

    updated = await service.update_watch(
        actor=owner,
        watch_id=created.id,
        name="Backend & AI",
        keywords=["Backend Engineer", "AI Engineer"],
        location=None,
        clear_location=True,
        is_enabled=False,
    )
    assert updated.name == "Backend & AI"
    assert updated.keywords == ("Backend Engineer", "AI Engineer")
    assert updated.location is None
    assert updated.is_enabled is False

    await service.delete_watch(actor=owner, watch_id=created.id)
    assert await service.list_watches(actor=owner) == []
    with pytest.raises(JobWatchNotFoundError):
        await service.delete_watch(actor=owner, watch_id=created.id)
