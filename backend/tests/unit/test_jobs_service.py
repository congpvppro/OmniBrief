"""Unit tests for JobsService, scan locking, SSRF check, and JobsPublicFacade."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest

from app.bootstrap import build_container
from app.core.actor import ActorContext
from app.infrastructure.http_safety import UnsafeOutboundUrlError
from app.modules.jobs.adapters.itviec import ItViecAdapter
from app.modules.jobs.errors import (
    InvalidJobWatchConfigError,
    JobWatchNotFoundError,
    UnsafeJobWatchUrlError,
)
from app.modules.jobs.ports import BoardFetchResult, RawJobCandidate
from app.modules.jobs.public import JobsPublicFacade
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


@pytest.mark.asyncio
async def test_jobs_service_three_track_dedup_prefers_ats_apply_url_and_isolates_failures() -> None:
    repo = InMemoryJobRepository()
    now = datetime.now(UTC)

    linkedin_adapter = FakeJobSourceAdapter(
        board_name="linkedin",
        candidates=[
            RawJobCandidate(
                board="linkedin",
                external_id="li-99",
                apply_url="https://vn.linkedin.com/jobs/view/ai-eng-99?utm_source=feed",
                title="Senior AI Engineer",
                company="Anthropic Vietnam",
                location_raw="TP.HCM",
                country="Vietnam",
                description_raw="<p>Short LinkedIn snippet.</p>",
                posted_at=now,
                source_tags=("Python",),
            ),
        ],
    )
    topdev_adapter = FakeJobSourceAdapter(
        board_name="topdev",
        candidates=[
            RawJobCandidate(
                board="topdev",
                external_id="td-99",
                apply_url="https://topdev.vn/detail-jobs/senior-ai-engineer-99",
                title="Senior AI Engineer",
                company="Công ty TNHH Anthropic Vietnam",
                location_raw="Ho Chi Minh",
                country="Vietnam",
                description_raw=(
                    "<p>Detailed Vietnamese &amp; English job description with "
                    "PyTorch, RAG, and LangGraph.</p>"
                ),
                posted_at=now,
                salary_min_amount=45_000_000,
                salary_max_amount=70_000_000,
                salary_currency="VND",
                salary_interval="monthly",
                salary_raw="45 - 70 triệu",
                source_tags=("PyTorch", "RAG"),
            ),
        ],
    )
    ats_adapter = FakeJobSourceAdapter(
        board_name="ats",
        candidates=[
            RawJobCandidate(
                board="ats",
                external_id="gh-99",
                apply_url="https://boards.greenhouse.io/anthropic/jobs/99",
                title="Senior AI Engineer",
                company="Anthropic Vietnam",
                location_raw="Ho Chi Minh City",
                country="Vietnam",
                description_raw="<p>Medium ATS description.</p>",
                posted_at=now,
                ats_board_url="https://boards.greenhouse.io/anthropic",
                source_tags=("greenhouse", "LLM"),
            ),
        ],
        completed_ats_urls=("https://boards.greenhouse.io/anthropic",),
    )

    class _ExplodingItviecAdapter:
        board_name = "itviec"

        async def fetch(self, *, watch: object, results_limit: int) -> BoardFetchResult:
            _ = (watch, results_limit)
            raise RuntimeError("Cloudflare 403 block")

    service = JobsService(
        repository=repo,
        adapters={
            "linkedin": linkedin_adapter,
            "topdev": topdev_adapter,
            "ats": ats_adapter,
            "itviec": _ExplodingItviecAdapter(),
        },
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")

    await service.create_watch(
        actor=actor,
        name="All Tracks",
        keywords=["AI Engineer"],
        location="Ho Chi Minh City",
        country="Vietnam",
        include_remote=True,
        ats_urls=["https://boards.greenhouse.io/anthropic"],
    )

    sync_res = await service.trigger_sync(actor=actor, background=False)
    assert sync_res.run.status == "partial"
    assert sync_res.run.boards_total == 4
    assert sync_res.run.boards_completed == 3
    assert sync_res.run.inserted_count == 1
    assert sync_res.run.deduped_count == 2
    assert sync_res.run.board_results_json["itviec"] == {
        "status": "failed",
        "fetched": 0,
        "inserted": 0,
        "updated": 0,
        "deduped": 0,
        "error": "itviec adapter error (RuntimeError): Cloudflare 403 block",
    }
    ats_result = sync_res.run.board_results_json["ats"]
    assert isinstance(ats_result, dict)
    assert ats_result["completed_ats_urls"] == ["https://boards.greenhouse.io/anthropic"]

    postings, total = await service.list_postings(actor=actor)
    assert total == 1
    posting = postings[0]
    assert posting.primary_board == "ats"
    assert posting.apply_url == "https://boards.greenhouse.io/anthropic/jobs/99"
    assert "Detailed Vietnamese & English job description" in posting.description_clean
    assert posting.salary_min == 45_000_000
    assert len(posting.seen_sources) == 3
    assert {s["board"] for s in posting.seen_sources} == {"linkedin", "topdev", "ats"}
    assert set(posting.source_tags) >= {"Python", "PyTorch", "RAG", "greenhouse", "LLM"}
    assert set(posting.skills) >= {"Python", "PyTorch", "RAG", "LLM"}


@pytest.mark.asyncio
async def test_bootstrap_wires_all_six_job_adapters_and_respects_vn_playwright_flag() -> None:
    container_enabled = build_container(
        settings=make_test_settings(
            jobs_playwright_vn_fallback=True, news_playwright_enabled=False
        ),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        job_repository=InMemoryJobRepository(),
    )
    meta = await container_enabled.jobs_service.get_boards_metadata(
        actor=ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")
    )
    assert {b.id for b in meta.boards} == {
        "linkedin",
        "indeed",
        "ats",
        "topdev",
        "vietnamworks",
        "itviec",
    }
    assert all(b.is_available for b in meta.boards)
    itviec_enabled = container_enabled.jobs_service._adapters["itviec"]
    assert isinstance(itviec_enabled, ItViecAdapter)
    assert itviec_enabled._browser_fetcher is not None
    if container_enabled.http_client is not None:
        await container_enabled.http_client.aclose()

    container_disabled = build_container(
        settings=make_test_settings(
            jobs_playwright_vn_fallback=False, news_playwright_enabled=True
        ),
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(),
        gmail_oauth_settings=make_test_gmail_oauth_settings(),
        jev_settings=make_test_jev_settings(),
        email_settings=make_test_email_settings(),
        db_health=FakeDatabaseHealthChecker(),
        news_repository=InMemoryNewsRepository(),
        email_repository=InMemoryEmailRepository(),
        job_repository=InMemoryJobRepository(),
    )
    itviec_disabled = container_disabled.jobs_service._adapters["itviec"]
    assert isinstance(itviec_disabled, ItViecAdapter)
    assert itviec_disabled._browser_fetcher is None
    if container_disabled.http_client is not None:
        await container_disabled.http_client.aclose()
