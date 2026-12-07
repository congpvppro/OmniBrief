"""Unit tests for JobsService, scan locking, SSRF check, and JobsPublicFacade."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from app.bootstrap import build_container
from app.core.actor import ActorContext
from app.infrastructure.http_safety import UnsafeOutboundUrlError
from app.modules.jobs.adapters.itviec import ItViecAdapter
from app.modules.jobs.errors import (
    InvalidJobWatchConfigError,
    JobPostingNotFoundError,
    JobWatchNotFoundError,
    UnsafeJobWatchUrlError,
)
from app.modules.jobs.ports import BoardFetchResult, JobPostingFilters, RawJobCandidate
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
        "watches_count": 1,
        "error": "RuntimeError during board scan",
        "errors": ["RuntimeError during board scan"],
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


@pytest.mark.asyncio
async def test_jobs_service_deadline_pruning_protects_saved_and_applied_and_counts_pruned() -> None:
    repo = InMemoryJobRepository()
    now = datetime.now(UTC)

    class _MutableAdapter:
        def __init__(self, board_name: str) -> None:
            self.board_name = board_name
            self.result = BoardFetchResult(board=board_name, candidates=())

        async def fetch(self, *, watch: object, results_limit: int) -> BoardFetchResult:
            _ = (watch, results_limit)
            return self.result

    linkedin = _MutableAdapter("linkedin")
    ats = _MutableAdapter("ats")
    service = JobsService(
        repository=repo,
        adapters={"linkedin": linkedin, "ats": ats},
        sync_config=JobsSyncConfig(max_age_days=21, dedup_window_days=30),
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")
    await service.create_watch(
        actor=actor,
        name="Prune Watch",
        keywords=["Engineer"],
        enabled_boards=["linkedin", "ats"],
        ats_urls=["https://boards.greenhouse.io/anthropic"],
    )

    linkedin.result = BoardFetchResult(
        board="linkedin",
        candidates=(
            RawJobCandidate(
                board="linkedin",
                external_id="exp-new",
                apply_url="https://vn.linkedin.com/jobs/view/exp-new",
                title="Expired New Role",
                company="Alpha",
                posted_at=now - timedelta(days=2),
                expires_at=now - timedelta(hours=1),
            ),
            RawJobCandidate(
                board="linkedin",
                external_id="exp-saved",
                apply_url="https://vn.linkedin.com/jobs/view/exp-saved",
                title="Expired Saved Role",
                company="Beta",
                posted_at=now - timedelta(days=2),
                expires_at=now + timedelta(days=5),
            ),
            RawJobCandidate(
                board="linkedin",
                external_id="old-ignored",
                apply_url="https://vn.linkedin.com/jobs/view/old-ignored",
                title="Old Undated Ignored Role",
                company="Gamma",
                posted_at=now - timedelta(days=25),
            ),
            RawJobCandidate(
                board="linkedin",
                external_id="active-new",
                apply_url="https://vn.linkedin.com/jobs/view/active-new",
                title="Active Fresh Role",
                company="Delta",
                posted_at=now - timedelta(days=1),
            ),
        ),
    )
    ats.result = BoardFetchResult(
        board="ats",
        candidates=(
            RawJobCandidate(
                board="ats",
                external_id="ats-applied",
                apply_url="https://boards.greenhouse.io/anthropic/jobs/101",
                title="ATS Applied Role",
                company="Anthropic",
                posted_at=now - timedelta(days=1),
                ats_board_url="https://boards.greenhouse.io/anthropic",
            ),
            RawJobCandidate(
                board="ats",
                external_id="ats-new-closed",
                apply_url="https://boards.greenhouse.io/anthropic/jobs/102",
                title="ATS Closed New Role",
                company="Anthropic",
                posted_at=now - timedelta(days=1),
                ats_board_url="https://boards.greenhouse.io/anthropic",
            ),
        ),
        board_scan_complete=True,
        completed_ats_urls=("https://boards.greenhouse.io/anthropic",),
    )

    # First sync seeds all 6 roles; exp-new (expires_at in past) and old-ignored (posted_at > 21d)
    # are already expired on arrival and pruned immediately (`new` -> hard-deleted).
    run1 = await service.trigger_sync(actor=actor, background=False)
    assert run1.run.inserted_count == 6
    assert run1.run.pruned_count == 2

    all_after_1, _ = await service.list_postings(actor=actor)
    by_title = {item.title: item for item in all_after_1}
    assert set(by_title) == {
        "Expired Saved Role",
        "Active Fresh Role",
        "ATS Applied Role",
        "ATS Closed New Role",
    }

    # Mark one saved and one applied, and expire the saved role's deadline in storage.
    saved_rec = await service.update_posting_status(
        actor=actor,
        posting_id=by_title["Expired Saved Role"].id,
        status="saved",
    )
    await service.update_posting_status(
        actor=actor,
        posting_id=by_title["ATS Applied Role"].id,
        status="applied",
    )
    from dataclasses import replace

    repo.postings[saved_rec.id] = replace(
        repo.postings[saved_rec.id],
        expires_at=now - timedelta(minutes=5),
    )

    # Second sync:
    # - LinkedIn only returns Active Fresh Role.
    # - ATS completes full scan for Anthropic with ONLY 0 jobs (both 101 & 102 closed!).
    # Expect:
    # - "ATS Closed New Role" (new) -> hard-deleted
    # - "ATS Applied Role" (applied) -> preserved with is_expired=True
    # - "Expired Saved Role" (saved, expires_at < now) -> preserved with is_expired=True
    # - "Active Fresh Role" -> still active
    # Total pruned_count = 3 (1 deleted + 2 newly flagged expired).
    linkedin.result = BoardFetchResult(
        board="linkedin",
        candidates=(linkedin.result.candidates[3],),
    )
    ats.result = BoardFetchResult(
        board="ats",
        candidates=(),
        board_scan_complete=True,
        completed_ats_urls=("https://boards.greenhouse.io/anthropic",),
    )

    run2 = await service.trigger_sync(actor=actor, background=False)
    assert run2.run.pruned_count == 3

    active_only, active_total = await service.list_postings(actor=actor)
    assert active_total == 1
    assert active_only[0].title == "Active Fresh Role"

    with_expired, total_with_expired = await service.list_postings(
        actor=actor,
        filters=JobPostingFilters(include_expired=True),
    )
    assert total_with_expired == 3
    expired_map = {p.title: p for p in with_expired}
    assert expired_map["Expired Saved Role"].is_expired is True
    assert expired_map["Expired Saved Role"].status == "saved"
    assert expired_map["ATS Applied Role"].is_expired is True
    assert expired_map["ATS Applied Role"].status == "applied"

    # Third sync with same state does NOT re-count already-expired protected postings.
    run3 = await service.trigger_sync(actor=actor, background=False)
    assert run3.run.pruned_count == 0

    # If ATS role 101 re-opens and is re-seen on an active scan, is_expired clears back to False.
    ats.result = BoardFetchResult(
        board="ats",
        candidates=(
            RawJobCandidate(
                board="ats",
                external_id="ats-applied",
                apply_url="https://boards.greenhouse.io/anthropic/jobs/101",
                title="ATS Applied Role",
                company="Anthropic",
                posted_at=now,
                ats_board_url="https://boards.greenhouse.io/anthropic",
            ),
        ),
        board_scan_complete=True,
        completed_ats_urls=("https://boards.greenhouse.io/anthropic",),
    )
    run4 = await service.trigger_sync(actor=actor, background=False)
    assert run4.run.pruned_count == 0
    reopened = await service.get_posting(actor=actor, posting_id=expired_map["ATS Applied Role"].id)
    assert reopened.is_expired is False


@pytest.mark.asyncio
async def test_jobs_service_never_prunes_ats_postings_when_scan_fails_or_is_incomplete() -> None:
    repo = InMemoryJobRepository()
    now = datetime.now(UTC)

    class _AtsAdapter:
        board_name = "ats"

        def __init__(self) -> None:
            self.fail = False

        async def fetch(self, *, watch: object, results_limit: int) -> BoardFetchResult:
            _ = (watch, results_limit)
            if self.fail:
                return BoardFetchResult(
                    board="ats",
                    candidates=(),
                    board_scan_complete=False,
                    completed_ats_urls=(),
                    error="ats (https://boards.greenhouse.io/anthropic) timed out",
                )
            return BoardFetchResult(
                board="ats",
                candidates=(
                    RawJobCandidate(
                        board="ats",
                        external_id="ats-1",
                        apply_url="https://boards.greenhouse.io/anthropic/jobs/1",
                        title="Research Engineer",
                        company="Anthropic",
                        posted_at=now,
                        ats_board_url="https://boards.greenhouse.io/anthropic",
                    ),
                ),
                board_scan_complete=True,
                completed_ats_urls=("https://boards.greenhouse.io/anthropic",),
            )

    ats = _AtsAdapter()
    linkedin = FakeJobSourceAdapter(
        board_name="linkedin",
        candidates=[
            RawJobCandidate(
                board="linkedin",
                external_id="li-1",
                apply_url="https://vn.linkedin.com/jobs/view/li-1",
                title="Backend Engineer",
                company="Acme",
                posted_at=now,
            ),
        ],
    )
    service = JobsService(
        repository=repo,
        adapters={"ats": ats, "linkedin": linkedin},
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")

    ats_watch = await service.create_watch(
        actor=actor,
        name="ATS Watch",
        keywords=["Research"],
        enabled_boards=["ats"],
        ats_urls=["https://boards.greenhouse.io/anthropic"],
    )
    li_watch = await service.create_watch(
        actor=actor,
        name="LinkedIn Only Watch",
        keywords=["Backend"],
        enabled_boards=["linkedin"],
        ats_urls=[],
    )

    initial_run = await service.trigger_sync(actor=actor, watch_id=ats_watch.id, background=False)
    assert initial_run.run.inserted_count == 1

    # Single-watch scan for LinkedIn only: ATS URL is not in completed_ats_urls -> keep ATS role.
    li_run = await service.trigger_sync(actor=actor, watch_id=li_watch.id, background=False)
    assert li_run.run.pruned_count == 0
    postings_after_li, total_li = await service.list_postings(actor=actor)
    assert total_li == 2
    assert any(p.title == "Research Engineer" for p in postings_after_li)

    # Full scan where ATS fails (partial run because LinkedIn succeeds):
    # ATS role MUST NOT be pruned.
    ats.fail = True
    partial_run = await service.trigger_sync(actor=actor, background=False)
    assert partial_run.run.status == "partial"
    assert partial_run.run.pruned_count == 0
    postings_after_fail, total_fail = await service.list_postings(actor=actor)
    assert total_fail == 2
    assert any(p.title == "Research Engineer" for p in postings_after_fail)


@pytest.mark.asyncio
async def test_jobs_service_ignored_age_fallback_cross_source_ats_pruning_and_delete() -> None:
    from dataclasses import replace

    repo = InMemoryJobRepository()
    now = datetime.now(UTC)

    class _DynamicAdapter:
        def __init__(self, board_name: str) -> None:
            self.board_name = board_name
            self.result = BoardFetchResult(board=board_name, candidates=())

        async def fetch(self, *, watch: object, results_limit: int) -> BoardFetchResult:
            _ = (watch, results_limit)
            return self.result

    linkedin = _DynamicAdapter("linkedin")
    ats = _DynamicAdapter("ats")
    service = JobsService(
        repository=repo,
        adapters={"linkedin": linkedin, "ats": ats},
        sync_config=JobsSyncConfig(max_age_days=21, dedup_window_days=30),
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")
    other = ActorContext(user_id=uuid4(), email="other@omnibrief.local", auth_mode="cookie")

    # Watch specifies tighter max_age_days=7.
    await service.create_watch(
        actor=actor,
        name="Short Window",
        keywords=["AI"],
        enabled_boards=["linkedin", "ats"],
        ats_urls=["https://boards.greenhouse.io/scaleai"],
        max_age_days=7,
    )

    linkedin.result = BoardFetchResult(
        board="linkedin",
        candidates=(
            RawJobCandidate(
                board="linkedin",
                external_id="li-ignored-undated",
                apply_url="https://vn.linkedin.com/jobs/view/ignored-undated",
                title="Undated Ignored Role",
                company="VNG",
                posted_at=None,
            ),
            RawJobCandidate(
                board="linkedin",
                external_id="li-merged-ats",
                apply_url="https://vn.linkedin.com/jobs/view/merged-ats",
                title="Staff AI Systems Engineer",
                company="Scale AI",
                location_raw="Remote",
                is_remote=True,
                posted_at=now - timedelta(days=1),
            ),
        ),
    )
    ats.result = BoardFetchResult(
        board="ats",
        candidates=(
            RawJobCandidate(
                board="ats",
                external_id="gh-merged",
                apply_url="https://boards.greenhouse.io/scaleai/jobs/777",
                title="Staff AI Systems Engineer",
                company="Scale AI",
                location_raw="Remote",
                is_remote=True,
                posted_at=now - timedelta(days=1),
                ats_board_url="https://boards.greenhouse.io/scaleai",
            ),
        ),
        board_scan_complete=True,
        completed_ats_urls=("https://boards.greenhouse.io/scaleai",),
    )

    run1 = await service.trigger_sync(actor=actor, background=False)
    assert run1.run.inserted_count == 2
    assert run1.run.deduped_count == 1
    assert run1.run.pruned_count == 0

    items, _ = await service.list_postings(actor=actor)
    by_title = {p.title: p for p in items}
    ignored_rec = await service.update_posting_status(
        actor=actor,
        posting_id=by_title["Undated Ignored Role"].id,
        status="ignored",
    )
    # Age first_seen_at past watch's 7-day max_age_days (with posted_at=None).
    repo.postings[ignored_rec.id] = replace(
        repo.postings[ignored_rec.id],
        first_seen_at=now - timedelta(days=8),
    )
    linkedin.result = BoardFetchResult(board="linkedin", candidates=())

    # On sync 2, Stage-2 merged posting is still returned by ATS -> MUST NOT be pruned!
    # Meanwhile undated ignored posting (> 7d first_seen_at) IS hard-deleted!
    run2 = await service.trigger_sync(actor=actor, background=False)
    assert run2.run.pruned_count == 1
    after_run2, total_run2 = await service.list_postings(actor=actor)
    assert total_run2 == 1
    merged_id = after_run2[0].id
    assert after_run2[0].title == "Staff AI Systems Engineer"

    # Now close it on ATS (empty completed scan) -> hard-deleted because status is `new`.
    ats.result = BoardFetchResult(
        board="ats",
        candidates=(),
        board_scan_complete=True,
        completed_ats_urls=("https://boards.greenhouse.io/scaleai",),
    )
    run3 = await service.trigger_sync(actor=actor, background=False)
    assert run3.run.pruned_count == 1
    _, total_run3 = await service.list_postings(actor=actor)
    assert total_run3 == 0

    # Verify delete_posting service enforces owner scope and raises JobPostingNotFoundError.
    with pytest.raises(JobPostingNotFoundError):
        await service.delete_posting(actor=other, posting_id=merged_id)
    with pytest.raises(JobPostingNotFoundError):
        await service.delete_posting(actor=actor, posting_id=merged_id)


@pytest.mark.asyncio
async def test_jobs_service_onboarding_multi_city_and_explicit_work_modes() -> None:
    repo = InMemoryJobRepository()
    seen_locations: list[tuple[str | None, bool]] = []

    class _RecordingLinkedInAdapter:
        board_name = "linkedin"

        async def fetch(self, *, watch: object, results_limit: int) -> BoardFetchResult:
            from app.modules.jobs.ports import JobWatchRecord

            _ = results_limit
            assert isinstance(watch, JobWatchRecord)
            seen_locations.append((watch.location, watch.include_remote))
            return BoardFetchResult(
                board="linkedin",
                candidates=(
                    RawJobCandidate(
                        board="linkedin",
                        external_id=f"li-{len(seen_locations)}",
                        apply_url=f"https://vn.linkedin.com/jobs/view/city-{len(seen_locations)}",
                        title=f"AI Engineer {len(seen_locations)}",
                        company="Acme",
                        location_raw=watch.location or "Vietnam",
                        posted_at=datetime.now(UTC),
                    ),
                ),
            )

    service = JobsService(
        repository=repo,
        adapters={"linkedin": _RecordingLinkedInAdapter()},
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")

    # 1. Explicit non-remote work_modes with empty cities must NOT force include_remote=True.
    watches_onsite, _ = await service.onboard_watches(
        actor=actor,
        roles=["ai_ml"],
        work_modes=["hybrid", "onsite"],
        cities=[],
        include_starter_ats=False,
        background=False,
    )
    assert len(watches_onsite) == 1
    assert watches_onsite[0].include_remote is False
    assert watches_onsite[0].location is None

    # 2. Both work_modes and cities empty defaults include_remote=True.
    watches_empty, _ = await service.onboard_watches(
        actor=actor,
        roles=["backend"],
        work_modes=[],
        cities=[],
        include_starter_ats=False,
        background=False,
    )
    assert len(watches_empty) == 1
    assert watches_empty[0].include_remote is True
    assert watches_empty[0].location == "Remote"

    # 3. Multiple cities + Global Remote creates one watch per distinct city and scans all together.
    seen_locations.clear()
    watches_multi, sync_multi = await service.onboard_watches(
        actor=actor,
        roles=["ai_ml", "backend"],
        work_modes=["onsite"],
        cities=["Ho Chi Minh City", "Ha Noi", "ho chi minh city", "Global Remote"],
        include_starter_ats=True,
        background=False,
    )
    assert len(watches_multi) == 3
    assert [(w.location, w.include_remote) for w in watches_multi] == [
        ("Ho Chi Minh City", False),
        ("Ha Noi", False),
        ("Remote", True),
    ]
    assert len(watches_multi[0].ats_urls) >= 3
    assert sync_multi.run.trigger_type == "onboarding"
    assert sync_multi.run.boards_total == 3
    assert sync_multi.run.boards_completed == 3
    assert sync_multi.run.fetched_count == 3
    assert seen_locations == [
        ("Ho Chi Minh City", False),
        ("Ha Noi", False),
        ("Remote", True),
    ]


@pytest.mark.asyncio
async def test_jobs_service_aggregates_board_results_across_multiple_watches() -> None:
    from app.modules.jobs.adapters.common import JobBoardHttpError
    from app.modules.jobs.ports import JobWatchRecord

    repo = InMemoryJobRepository()
    now = datetime.now(UTC)

    class _MultiWatchLinkedInAdapter:
        board_name = "linkedin"

        async def fetch(self, *, watch: object, results_limit: int) -> BoardFetchResult:
            _ = results_limit
            assert isinstance(watch, JobWatchRecord)
            if watch.location == "Ha Noi":
                raise JobBoardHttpError("Job Board returned HTTP 429.", status_code=429)
            return BoardFetchResult(
                board="linkedin",
                candidates=(
                    RawJobCandidate(
                        board="linkedin",
                        external_id="li-hcmc-1",
                        apply_url="https://vn.linkedin.com/jobs/view/hcmc-1",
                        title="AI Engineer",
                        company="Alpha",
                        location_raw="Ho Chi Minh City",
                        posted_at=now,
                    ),
                    RawJobCandidate(
                        board="linkedin",
                        external_id="li-hcmc-2",
                        apply_url="https://vn.linkedin.com/jobs/view/hcmc-2",
                        title="Backend Engineer",
                        company="Beta",
                        location_raw="Ho Chi Minh City",
                        posted_at=now,
                    ),
                ),
            )

    class _MultiWatchIndeedAdapter:
        board_name = "indeed"

        async def fetch(self, *, watch: object, results_limit: int) -> BoardFetchResult:
            _ = results_limit
            assert isinstance(watch, JobWatchRecord)
            slug = "hn" if watch.location == "Ha Noi" else "hcmc"
            return BoardFetchResult(
                board="indeed",
                candidates=(
                    RawJobCandidate(
                        board="indeed",
                        external_id=f"in-{slug}",
                        apply_url=f"https://vn.indeed.com/viewjob?jk={slug}",
                        title=f"Data Engineer ({slug})",
                        company=f"Gamma {slug}",
                        location_raw=watch.location or "Vietnam",
                        posted_at=now,
                    ),
                ),
            )

    service = JobsService(
        repository=repo,
        adapters={
            "linkedin": _MultiWatchLinkedInAdapter(),
            "indeed": _MultiWatchIndeedAdapter(),
        },
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")
    await service.create_watch(
        actor=actor,
        name="HCMC Watch",
        keywords=["Engineer"],
        location="Ho Chi Minh City",
        enabled_boards=["linkedin", "indeed"],
    )
    await service.create_watch(
        actor=actor,
        name="Hanoi Watch",
        keywords=["Engineer"],
        location="Ha Noi",
        enabled_boards=["linkedin", "indeed"],
    )

    sync_res = await service.trigger_sync(actor=actor, background=False)
    assert sync_res.run.status == "partial"
    assert sync_res.run.boards_total == 4
    assert sync_res.run.boards_completed == 3
    assert sync_res.run.fetched_count == 4
    assert sync_res.run.inserted_count == 4

    li_entry = sync_res.run.board_results_json["linkedin"]
    assert isinstance(li_entry, dict)
    assert li_entry["status"] == "partial"
    assert li_entry["fetched"] == 2
    assert li_entry["inserted"] == 2
    assert li_entry["watches_count"] == 2
    assert li_entry["error"] == "Job Board returned HTTP 429."
    assert li_entry["errors"] == ["Job Board returned HTTP 429."]

    in_entry = sync_res.run.board_results_json["indeed"]
    assert isinstance(in_entry, dict)
    assert in_entry["status"] == "completed"
    assert in_entry["fetched"] == 2
    assert in_entry["inserted"] == 2
    assert in_entry["watches_count"] == 2
    assert in_entry["error"] is None


@pytest.mark.asyncio
async def test_jobs_service_watch_scoped_sync_does_not_overprune_longer_watch_postings() -> None:
    from dataclasses import replace

    repo = InMemoryJobRepository()
    now = datetime.now(UTC)

    linkedin = FakeJobSourceAdapter(
        board_name="linkedin",
        candidates=[
            RawJobCandidate(
                board="linkedin",
                external_id="li-10d",
                apply_url="https://vn.linkedin.com/jobs/view/undated-10d",
                title="10-Day Undated Role",
                company="LongWindow Co",
                posted_at=None,
            ),
        ],
    )
    indeed = FakeJobSourceAdapter(board_name="indeed", candidates=[])

    service = JobsService(
        repository=repo,
        adapters={"linkedin": linkedin, "indeed": indeed},
        sync_config=JobsSyncConfig(max_age_days=21, dedup_window_days=30),
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")

    long_watch = await service.create_watch(
        actor=actor,
        name="Long 21d Watch",
        keywords=["Engineer"],
        enabled_boards=["linkedin"],
        max_age_days=21,
    )
    short_watch = await service.create_watch(
        actor=actor,
        name="Short 3d Watch",
        keywords=["Engineer"],
        enabled_boards=["indeed"],
        max_age_days=3,
    )

    await service.trigger_sync(actor=actor, watch_id=long_watch.id, background=False)
    items, total = await service.list_postings(actor=actor)
    assert total == 1
    repo.postings[items[0].id] = replace(
        repo.postings[items[0].id],
        first_seen_at=now - timedelta(days=10),
    )

    # Scoped single-watch scan on 3-day watch MUST NOT prune 10-day undated posting from 21d watch.
    scoped_res = await service.trigger_sync(actor=actor, watch_id=short_watch.id, background=False)
    assert scoped_res.run.pruned_count == 0
    _, total_after_scoped = await service.list_postings(actor=actor)
    assert total_after_scoped == 1

    # Full scan across both watches MUST ALSO preserve 10-day posting from 21d watch.
    full_res = await service.trigger_sync(actor=actor, background=False)
    assert full_res.run.pruned_count == 0
    _, total_after_full = await service.list_postings(actor=actor)
    assert total_after_full == 1


@pytest.mark.asyncio
async def test_jobs_service_sanitizes_unknown_board_and_sync_exceptions() -> None:
    import httpx

    from app.modules.jobs.ports import PruneExpiredPostingsResult

    repo = InMemoryJobRepository()

    class _RaisingAdapter:
        def __init__(self, board_name: str, exc: Exception) -> None:
            self.board_name = board_name
            self._exc = exc

        async def fetch(self, *, watch: object, results_limit: int) -> BoardFetchResult:
            _ = (watch, results_limit)
            raise self._exc

    req = httpx.Request("GET", "https://vietnamworks.com/api")
    http_status_exc = httpx.HTTPStatusError(
        "secret internal response body",
        request=req,
        response=httpx.Response(503, request=req),
    )

    service = JobsService(
        repository=repo,
        adapters={
            "linkedin": _RaisingAdapter(
                "linkedin",
                RuntimeError("SELECT * FROM users WHERE token='pg_secret_123'"),
            ),
            "indeed": _RaisingAdapter("indeed", TimeoutError("internal socket fd=19")),
            "topdev": _RaisingAdapter(
                "topdev",
                UnsafeOutboundUrlError("Outbound URL resolves to a non-public IP address."),
            ),
            "vietnamworks": _RaisingAdapter("vietnamworks", http_status_exc),
        },
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")
    await service.create_watch(
        actor=actor,
        name="Sanitize Watch",
        keywords=["AI"],
        enabled_boards=["linkedin", "indeed", "topdev", "vietnamworks"],
    )

    res = await service.trigger_sync(actor=actor, background=False)
    assert res.run.status == "failed"
    assert res.run.error_summary is not None
    assert "pg_secret_123" not in res.run.error_summary
    assert "SELECT" not in res.run.error_summary
    assert res.run.board_results_json["linkedin"] == {
        "status": "failed",
        "fetched": 0,
        "inserted": 0,
        "updated": 0,
        "deduped": 0,
        "watches_count": 1,
        "error": "RuntimeError during board scan",
        "errors": ["RuntimeError during board scan"],
    }
    assert res.run.board_results_json["indeed"]["error"] == "Timed out waiting for board response"  # type: ignore[index]
    assert (
        res.run.board_results_json["topdev"]["error"]  # type: ignore[index]
        == "Outbound URL resolves to a non-public IP address."
    )
    assert (
        res.run.board_results_json["vietnamworks"]["error"]  # type: ignore[index]
        == "Upstream board returned HTTP 503"
    )

    # Also verify outer _execute_acquired_sync failure sanitizes raw SQL/password exceptions.
    async def _exploding_prune(**_kwargs: object) -> PruneExpiredPostingsResult:
        raise RuntimeError("FATAL: password authentication failed for postgresql://admin:pw@db")

    repo_outer = InMemoryJobRepository()
    repo_outer.prune_expired_postings = _exploding_prune  # type: ignore[method-assign]
    outer_service = JobsService(
        repository=repo_outer,
        adapters={"linkedin": FakeJobSourceAdapter(board_name="linkedin", candidates=[])},
        url_validator=_reject_internal_url,
    )
    await outer_service.create_watch(
        actor=actor,
        name="Outer Fail Watch",
        keywords=["AI"],
        enabled_boards=["linkedin"],
    )
    outer_res = await outer_service.trigger_sync(actor=actor, background=False)
    assert outer_res.run.status == "failed"
    assert outer_res.run.error_summary == "RuntimeError during board scan"
    assert "password" not in outer_res.run.error_summary


@pytest.mark.asyncio
async def test_jobs_service_rejects_unknown_enabled_boards_on_create_and_update() -> None:
    repo = InMemoryJobRepository()
    service = JobsService(
        repository=repo,
        adapters={},
        url_validator=_reject_internal_url,
    )
    actor = ActorContext(user_id=uuid4(), email="owner@omnibrief.local", auth_mode="cookie")

    with pytest.raises(InvalidJobWatchConfigError):
        await service.create_watch(
            actor=actor,
            name="Unknown Board Watch",
            keywords=["AI Engineer"],
            enabled_boards=["linkedin", "unknown_board"],
        )

    valid_watch = await service.create_watch(
        actor=actor,
        name="Valid Watch",
        keywords=["AI Engineer"],
        enabled_boards=["linkedin", "topdev"],
    )
    with pytest.raises(InvalidJobWatchConfigError):
        await service.update_watch(
            actor=actor,
            watch_id=valid_watch.id,
            enabled_boards=["bogus_board"],
        )
