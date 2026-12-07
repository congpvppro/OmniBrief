"""Unit tests for SqlJobRepository query bounds and InMemoryJobRepository dedup/locking."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql

from app.modules.jobs.domain import (
    canonicalize_job_url,
    compute_canonical_url_hash,
    compute_dedup_fingerprint,
    normalize_company_name,
)
from app.modules.jobs.ports import (
    JobPostingFilters,
    NewJobWatchData,
    UpdateJobWatchData,
    UpsertJobPostingData,
)
from app.modules.jobs.repository import SqlJobRepository, merge_seen_sources
from tests.conftest import InMemoryJobRepository


class _FakeResult:
    def __init__(self, *, scalar_value: Any = None, all_rows: list[Any] | None = None) -> None:
        self._scalar_value = scalar_value
        self._all_rows = all_rows or []

    def scalars(self) -> _FakeResult:
        return self

    def scalar_one_or_none(self) -> Any:
        return self._scalar_value

    def all(self) -> list[Any]:
        return list(self._all_rows)


class _FakeAsyncSession:
    def __init__(self, on_execute: Callable[[Any], _FakeResult]) -> None:
        self._on_execute = on_execute

    async def __aenter__(self) -> _FakeAsyncSession:
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None

    async def execute(self, stmt: Any, params: Any = None) -> _FakeResult:
        _ = params
        return self._on_execute(stmt)

    async def scalar(self, stmt: Any, params: Any = None) -> Any:
        _ = params
        return self._on_execute(stmt)._scalar_value

    async def scalars(self, stmt: Any, params: Any = None) -> _FakeResult:
        _ = params
        return self._on_execute(stmt)


def _compile_pg(stmt: Any) -> str:
    dialect_factory: Any = postgresql.dialect
    return str(stmt.compile(dialect=dialect_factory()))


@pytest.mark.asyncio
async def test_sql_job_repository_list_postings_enforces_owner_scope_and_bounds() -> None:
    owner_id = uuid4()
    compiled_sql: list[str] = []

    def _on_execute(stmt: Any) -> _FakeResult:
        compiled_sql.append(_compile_pg(stmt))
        return _FakeResult(scalar_value=0, all_rows=[])

    repo = SqlJobRepository(lambda: _FakeAsyncSession(_on_execute))  # type: ignore[arg-type]
    items, total = await repo.list_job_postings(
        owner_id=owner_id,
        filters=JobPostingFilters(status="new", role_category="ai_ml", query="100%_test"),
        limit=25,
        offset=10,
    )

    assert items == []
    assert total == 0
    assert len(compiled_sql) == 2
    list_sql = compiled_sql[1].lower()
    assert "job_postings.owner_id" in list_sql
    assert "limit" in list_sql
    assert "offset" in list_sql


@pytest.mark.asyncio
async def test_in_memory_job_repository_two_stage_dedup_and_single_run_lock() -> None:
    repo = InMemoryJobRepository()
    owner_id = uuid4()
    other_owner_id = uuid4()
    now = datetime.now(UTC)

    watch = await repo.create_watch(
        owner_id=owner_id,
        data=NewJobWatchData(
            name="AI Vietnam",
            keywords=("AI Engineer",),
            location="Ho Chi Minh City",
            country="Vietnam",
            include_remote=True,
            enabled_boards=("linkedin", "indeed"),
            ats_urls=(),
        ),
    )
    assert len(await repo.list_watches(owner_id=owner_id)) == 1
    assert await repo.list_watches(owner_id=other_owner_id) == []
    assert watch.name == "AI Vietnam"

    fp = compute_dedup_fingerprint(
        company="Acme AI Corp",
        title="Senior AI Engineer",
        city="Ho Chi Minh City",
        work_mode="hybrid",
    )
    li_url = canonicalize_job_url("https://vn.linkedin.com/jobs/view/111/")
    in_url = canonicalize_job_url("https://vn.indeed.com/viewjob?jk=222")

    res1 = await repo.upsert_job_postings(
        owner_id=owner_id,
        dedup_window_days=30,
        postings=[
            UpsertJobPostingData(
                primary_board="linkedin",
                external_id="li-111",
                apply_url=li_url,
                canonical_url_hash=compute_canonical_url_hash(li_url),
                dedup_fingerprint=fp,
                title="Senior AI Engineer",
                company="Acme AI Corp",
                company_normalized=normalize_company_name("Acme AI Corp"),
                location_raw="Ho Chi Minh City",
                country="Vietnam",
                city="Ho Chi Minh City",
                role_category="ai_ml",
                work_mode="hybrid",
                seniority="senior",
                employment_type="full_time",
                salary_min=None,
                salary_max=None,
                salary_currency=None,
                salary_interval=None,
                salary_raw=None,
                source_tags=("Python",),
                labels=("ai-ml", "hybrid"),
                skills=("Python",),
                description_clean="Short summary.",
                seen_sources=(
                    {
                        "board": "linkedin",
                        "external_id": "li-111",
                        "apply_url": li_url,
                        "seen_at": now.isoformat(),
                    },
                ),
                raw_metadata_json={"site": "linkedin"},
                expires_at=None,
                posted_at=now - timedelta(days=1),
                fetched_at=now,
            )
        ],
    )
    assert res1.inserted_count == 1
    assert res1.deduped_count == 0

    # Stage 2 fingerprint merge from Indeed with richer description and salary.
    res2 = await repo.upsert_job_postings(
        owner_id=owner_id,
        dedup_window_days=30,
        postings=[
            UpsertJobPostingData(
                primary_board="indeed",
                external_id="in-222",
                apply_url=in_url,
                canonical_url_hash=compute_canonical_url_hash(in_url),
                dedup_fingerprint=fp,
                title="Senior AI Engineer",
                company="Acme AI",
                company_normalized=normalize_company_name("Acme AI"),
                location_raw="TP.HCM",
                country="Vietnam",
                city="Ho Chi Minh City",
                role_category="ai_ml",
                work_mode="hybrid",
                seniority="senior",
                employment_type="full_time",
                salary_min=40_000_000,
                salary_max=60_000_000,
                salary_currency="VND",
                salary_interval="monthly",
                salary_raw="40 - 60 triệu",
                source_tags=("PyTorch",),
                labels=("ai-ml", "hybrid", "salary-disclosed"),
                skills=("PyTorch",),
                description_clean="Full detailed job description with RAG and PyTorch stack.",
                seen_sources=(
                    {
                        "board": "indeed",
                        "external_id": "in-222",
                        "apply_url": in_url,
                        "seen_at": now.isoformat(),
                    },
                ),
                raw_metadata_json={"site": "indeed"},
                expires_at=None,
                posted_at=now,
                fetched_at=now,
            )
        ],
    )
    assert res2.inserted_count == 0
    assert res2.deduped_count == 1

    postings, total = await repo.list_job_postings(
        owner_id=owner_id, filters=JobPostingFilters(), limit=20, offset=0
    )
    assert total == 1
    merged = postings[0]
    assert len(merged.seen_sources) == 2
    assert merged.salary_min == 40_000_000
    assert "Full detailed job description" in merged.description_clean
    assert set(merged.skills) == {"Python", "PyTorch"}

    # Per-owner single-run scan lock prevents concurrent runs.
    async with repo.sync_execution_lock(
        owner_id=owner_id, trigger_type="manual", boards_total=2, stale_after_seconds=600.0
    ) as acq1:
        assert acq1.acquired is True
        async with repo.sync_execution_lock(
            owner_id=owner_id, trigger_type="manual", boards_total=2, stale_after_seconds=600.0
        ) as acq2:
            assert acq2.acquired is False
            assert acq2.run.id == acq1.run.id

    # Facets respect owner_id, status, and include_expired.
    facets_all = await repo.get_job_posting_facets(owner_id=owner_id)
    assert [(f.value, f.count) for f in facets_all.role_categories] == [("ai_ml", 1)]
    assert [(f.value, f.count) for f in facets_all.boards] == [("linkedin", 1)]
    assert {f.value: f.count for f in facets_all.top_skills} == {"Python": 1, "PyTorch": 1}
    other_facets = await repo.get_job_posting_facets(owner_id=other_owner_id)
    assert other_facets.role_categories == ()


@pytest.mark.asyncio
async def test_sql_job_repository_facets_enforces_owner_scope_and_filters() -> None:
    owner_id = uuid4()
    compiled_sql: list[str] = []

    def _on_execute(stmt: Any) -> _FakeResult:
        compiled_sql.append(_compile_pg(stmt))
        return _FakeResult(all_rows=[])

    repo = SqlJobRepository(lambda: _FakeAsyncSession(_on_execute))  # type: ignore[arg-type]
    facets = await repo.get_job_posting_facets(
        owner_id=owner_id,
        status="saved",
        include_expired=False,
    )

    assert facets.role_categories == ()
    assert len(compiled_sql) == 6
    for sql_text in compiled_sql:
        lowered = sql_text.lower()
        assert "job_postings.owner_id" in lowered
        assert "job_postings.is_expired" in lowered
        assert "job_postings.status" in lowered


@pytest.mark.asyncio
async def test_sql_job_repository_watch_update_and_delete_enforce_owner_scope() -> None:
    owner_id = uuid4()
    watch_id = uuid4()
    compiled_sql: list[str] = []

    def _on_execute(stmt: Any) -> _FakeResult:
        compiled_sql.append(_compile_pg(stmt))
        return _FakeResult(scalar_value=None)

    class _FakeSessionWithBegin(_FakeAsyncSession):
        def begin(self) -> _FakeSessionWithBegin:
            return self

    repo = SqlJobRepository(lambda: _FakeSessionWithBegin(_on_execute))  # type: ignore[arg-type]
    updated = await repo.update_watch(
        owner_id=owner_id,
        watch_id=watch_id,
        data=UpdateJobWatchData(name="Updated AI Watch", is_enabled=False),
    )
    assert updated is None

    deleted = await repo.delete_watch(owner_id=owner_id, watch_id=watch_id)
    assert deleted is False
    assert len(compiled_sql) == 2
    assert "update job_watches" in compiled_sql[0].lower()
    assert "job_watches.owner_id" in compiled_sql[0].lower()
    assert "job_watches.id" in compiled_sql[0].lower()
    assert "delete from job_watches" in compiled_sql[1].lower()
    assert "job_watches.owner_id" in compiled_sql[1].lower()
    assert "job_watches.id" in compiled_sql[1].lower()


@pytest.mark.asyncio
async def test_dedup_window_boundary_and_ats_url_preference() -> None:
    repo = InMemoryJobRepository()
    owner_id = uuid4()
    now = datetime.now(UTC)
    old_seen = now - timedelta(days=35)
    fp = compute_dedup_fingerprint(
        company="Scale AI",
        title="ML Infrastructure Engineer",
        city="Remote",
        work_mode="remote",
    )
    li_url = canonicalize_job_url("https://www.linkedin.com/jobs/view/scale-1")
    ats_url = canonicalize_job_url("https://boards.greenhouse.io/scaleai/jobs/777")

    # Existing posting older than 30-day dedup_window_days should NOT merge on Stage 2.
    await repo.upsert_job_postings(
        owner_id=owner_id,
        dedup_window_days=30,
        postings=[
            UpsertJobPostingData(
                primary_board="linkedin",
                external_id="li-old",
                apply_url=li_url,
                canonical_url_hash=compute_canonical_url_hash(li_url),
                dedup_fingerprint=fp,
                title="ML Infrastructure Engineer",
                company="Scale AI",
                company_normalized=normalize_company_name("Scale AI"),
                location_raw="Remote",
                country=None,
                city=None,
                role_category="ai_ml",
                work_mode="remote",
                seniority="unknown",
                employment_type="unknown",
                salary_min=None,
                salary_max=None,
                salary_currency=None,
                salary_interval=None,
                salary_raw=None,
                source_tags=("Python",),
                labels=("ai-ml",),
                skills=("Python",),
                description_clean="Old LinkedIn copy",
                seen_sources=(
                    {"board": "linkedin", "apply_url": li_url, "seen_at": old_seen.isoformat()},
                ),
                raw_metadata_json={},
                expires_at=None,
                posted_at=old_seen,
                fetched_at=old_seen,
            )
        ],
    )

    res_new = await repo.upsert_job_postings(
        owner_id=owner_id,
        dedup_window_days=30,
        postings=[
            UpsertJobPostingData(
                primary_board="ats",
                external_id="gh-777",
                apply_url=ats_url,
                canonical_url_hash=compute_canonical_url_hash(ats_url),
                dedup_fingerprint=fp,
                title="ML Infrastructure Engineer",
                company="Scale AI",
                company_normalized=normalize_company_name("Scale AI"),
                location_raw="Remote",
                country=None,
                city=None,
                role_category="ai_ml",
                work_mode="remote",
                seniority="senior",
                employment_type="full_time",
                salary_min=None,
                salary_max=None,
                salary_currency=None,
                salary_interval=None,
                salary_raw=None,
                source_tags=("greenhouse",),
                labels=("ai-ml", "remote"),
                skills=("Kubernetes",),
                description_clean="Direct ATS copy",
                seen_sources=({"board": "ats", "apply_url": ats_url, "seen_at": now.isoformat()},),
                raw_metadata_json={"ats_type": "greenhouse"},
                expires_at=None,
                posted_at=now,
                fetched_at=now,
            )
        ],
    )
    assert res_new.inserted_count == 1
    assert res_new.deduped_count == 0

    merged_sources = merge_seen_sources(
        [{"board": "ats", "apply_url": ats_url, "seen_at": old_seen.isoformat()}],
        [
            {
                "board": "ats",
                "apply_url": ats_url,
                "seen_at": now.isoformat(),
                "ats_board_url": "https://boards.greenhouse.io/scaleai",
            }
        ],
    )
    assert len(merged_sources) == 1
    assert merged_sources[0]["seen_at"] == now.isoformat()
    assert merged_sources[0]["ats_board_url"] == "https://boards.greenhouse.io/scaleai"


@pytest.mark.asyncio
async def test_sql_job_repository_prune_and_delete_posting_compile_with_owner_scope() -> None:
    owner_id = uuid4()
    posting_id = uuid4()
    missing_ats_id = uuid4()
    seen_ats_id = uuid4()
    now = datetime.now(UTC)
    compiled_sql: list[str] = []

    class _FakePruneResult(_FakeResult):
        pass

    class _FakeSessionWithBegin(_FakeAsyncSession):
        def begin(self) -> _FakeSessionWithBegin:
            return self

    seen_url = canonicalize_job_url("https://boards.greenhouse.io/acme/jobs/1")
    seen_hash = compute_canonical_url_hash(seen_url)
    missing_url = canonicalize_job_url("https://boards.greenhouse.io/acme/jobs/2")
    missing_hash = compute_canonical_url_hash(missing_url)

    def _on_execute(stmt: Any) -> _FakeResult:
        sql_text = _compile_pg(stmt)
        compiled_sql.append(sql_text)
        lowered = sql_text.lower()
        if lowered.startswith("select"):
            return _FakePruneResult(
                all_rows=[
                    (
                        seen_ats_id,
                        seen_hash,
                        seen_url,
                        {"ats_board_url": "https://boards.greenhouse.io/acme"},
                        [],
                    ),
                    (
                        missing_ats_id,
                        missing_hash,
                        missing_url,
                        {"ats_board_url": "https://boards.greenhouse.io/acme"},
                        [],
                    ),
                ]
            )
        if lowered.startswith("delete from job_postings") and len(compiled_sql) == 2:
            return _FakeResult(all_rows=[missing_ats_id])
        if lowered.startswith("update job_postings"):
            return _FakeResult(all_rows=[uuid4()])
        return _FakeResult(scalar_value=posting_id)

    repo = SqlJobRepository(lambda: _FakeSessionWithBegin(_on_execute))  # type: ignore[arg-type]
    prune_res = await repo.prune_expired_postings(
        owner_id=owner_id,
        now=now,
        max_age_days=21,
        completed_ats_urls=["https://boards.greenhouse.io/acme"],
        seen_ats_url_hashes={"https://boards.greenhouse.io/acme": {seen_hash}},
    )
    assert prune_res.deleted_count == 1
    assert prune_res.marked_expired_count == 1
    assert prune_res.total_count == 2

    deleted = await repo.delete_job_posting(owner_id=owner_id, posting_id=posting_id)
    assert deleted is True

    assert len(compiled_sql) == 4
    select_sql = compiled_sql[0].lower()
    delete_prune_sql = compiled_sql[1].lower()
    update_prune_sql = compiled_sql[2].lower()
    manual_delete_sql = compiled_sql[3].lower()

    assert "job_postings.owner_id" in select_sql
    assert "delete from job_postings" in delete_prune_sql
    assert "job_postings.owner_id" in delete_prune_sql
    assert "job_postings.expires_at" in delete_prune_sql
    assert "coalesce" in delete_prune_sql
    assert "job_postings.id in" in delete_prune_sql
    assert "update job_postings" in update_prune_sql
    assert "is_expired" in update_prune_sql
    assert "job_postings.owner_id" in update_prune_sql
    assert "delete from job_postings" in manual_delete_sql
    assert "job_postings.owner_id" in manual_delete_sql
    assert "job_postings.id" in manual_delete_sql


@pytest.mark.asyncio
async def test_stage2_ats_upgrade_updates_canonical_url_hash_for_subsequent_stage1_match() -> None:
    from dataclasses import replace

    repo = InMemoryJobRepository()
    owner_id = uuid4()
    now = datetime.now(UTC)
    initial_seen = now - timedelta(days=20)
    fp = compute_dedup_fingerprint(
        company="Anthropic",
        title="Research Engineer",
        city="Remote",
        work_mode="remote",
    )
    li_url = canonicalize_job_url("https://www.linkedin.com/jobs/view/anth-1")
    ats_url = canonicalize_job_url("https://boards.greenhouse.io/anthropic/jobs/101")
    ats_hash = compute_canonical_url_hash(ats_url)

    def _make_item(
        *,
        board: str,
        external_id: str,
        url: str,
        fetched_at: datetime,
    ) -> UpsertJobPostingData:
        return UpsertJobPostingData(
            primary_board=board,
            external_id=external_id,
            apply_url=url,
            canonical_url_hash=compute_canonical_url_hash(url),
            dedup_fingerprint=fp,
            title="Research Engineer",
            company="Anthropic",
            company_normalized=normalize_company_name("Anthropic"),
            location_raw="Remote",
            country=None,
            city=None,
            role_category="ai_ml",
            work_mode="remote",
            seniority="senior",
            employment_type="full_time",
            salary_min=None,
            salary_max=None,
            salary_currency=None,
            salary_interval=None,
            salary_raw=None,
            source_tags=("Python",),
            labels=("ai-ml", "remote"),
            skills=("Python",),
            description_clean="Build safe frontier AI.",
            seen_sources=({"board": board, "apply_url": url, "seen_at": fetched_at.isoformat()},),
            raw_metadata_json={"board": board},
            expires_at=None,
            posted_at=fetched_at,
            fetched_at=fetched_at,
        )

    res1 = await repo.upsert_job_postings(
        owner_id=owner_id,
        dedup_window_days=30,
        postings=[
            _make_item(board="linkedin", external_id="li-1", url=li_url, fetched_at=initial_seen)
        ],
    )
    assert res1.inserted_count == 1

    res2 = await repo.upsert_job_postings(
        owner_id=owner_id,
        dedup_window_days=30,
        postings=[
            _make_item(
                board="ats",
                external_id="gh-101",
                url=ats_url,
                fetched_at=initial_seen + timedelta(hours=1),
            )
        ],
    )
    assert res2.inserted_count == 0
    assert res2.deduped_count == 1

    items, total = await repo.list_job_postings(owner_id=owner_id, filters=JobPostingFilters())
    assert total == 1
    assert items[0].primary_board == "ats"
    assert items[0].apply_url == ats_url
    assert items[0].canonical_url_hash == ats_hash

    # Age last_seen_at past dedup_window_days=30: subsequent ATS scan MUST hit Stage-1 hash!
    repo.postings[items[0].id] = replace(items[0], last_seen_at=now - timedelta(days=40))

    res3 = await repo.upsert_job_postings(
        owner_id=owner_id,
        dedup_window_days=30,
        postings=[_make_item(board="ats", external_id="gh-101", url=ats_url, fetched_at=now)],
    )
    assert res3.inserted_count == 0
    assert res3.updated_count == 1
    assert res3.deduped_count == 0
    _, total_after = await repo.list_job_postings(owner_id=owner_id, filters=JobPostingFilters())
    assert total_after == 1


@pytest.mark.asyncio
async def test_sql_job_repository_stage2_ats_upgrade_updates_canonical_url_hash() -> None:
    from app.modules.jobs.models import JobPostingModel

    owner_id = uuid4()
    now = datetime.now(UTC)
    fp = compute_dedup_fingerprint(
        company="Anthropic",
        title="Research Engineer",
        city="Remote",
        work_mode="remote",
    )
    li_url = canonicalize_job_url("https://www.linkedin.com/jobs/view/anth-2")
    li_hash = compute_canonical_url_hash(li_url)
    ats_url = canonicalize_job_url("https://boards.greenhouse.io/anthropic/jobs/202")
    ats_hash = compute_canonical_url_hash(ats_url)

    existing_row = JobPostingModel(
        id=uuid4(),
        owner_id=owner_id,
        primary_board="linkedin",
        external_id="li-2",
        apply_url=li_url,
        canonical_url_hash=li_hash,
        dedup_fingerprint=fp,
        title="Research Engineer",
        company="Anthropic",
        company_normalized=normalize_company_name("Anthropic"),
        location_raw="Remote",
        country=None,
        city=None,
        role_category="ai_ml",
        work_mode="remote",
        seniority="senior",
        employment_type="full_time",
        source_tags=[],
        labels=[],
        skills=[],
        description_clean="Short",
        seen_sources=[{"board": "linkedin", "apply_url": li_url, "seen_at": now.isoformat()}],
        raw_metadata_json={},
        status="new",
        is_expired=False,
        expires_at=None,
        posted_at=now,
        first_seen_at=now,
        last_seen_at=now,
        created_at=now,
        updated_at=now,
    )

    class _FakeStage2Session(_FakeAsyncSession):
        def __init__(self) -> None:
            self.calls: list[str] = []
            self.flushed = False
            super().__init__(self._handle)

        def begin(self) -> _FakeStage2Session:
            return self

        async def flush(self) -> None:
            self.flushed = True

        def _handle(self, stmt: Any) -> _FakeResult:
            sql_text = _compile_pg(stmt)
            self.calls.append(sql_text)
            idx = len(self.calls)
            if idx == 1:
                return _FakeResult(scalar_value=None)  # Stage 1 miss
            if idx == 2:
                return _FakeResult(scalar_value=existing_row)  # Stage 2 hit
            return _FakeResult(scalar_value=None)  # No collision on canonical_url_hash

    fake_session = _FakeStage2Session()
    repo = SqlJobRepository(lambda: fake_session)  # type: ignore[arg-type]

    res = await repo.upsert_job_postings(
        owner_id=owner_id,
        dedup_window_days=30,
        postings=[
            UpsertJobPostingData(
                primary_board="ats",
                external_id="gh-202",
                apply_url=ats_url,
                canonical_url_hash=ats_hash,
                dedup_fingerprint=fp,
                title="Research Engineer",
                company="Anthropic",
                company_normalized=normalize_company_name("Anthropic"),
                location_raw="Remote",
                country=None,
                city=None,
                role_category="ai_ml",
                work_mode="remote",
                seniority="senior",
                employment_type="full_time",
                salary_min=None,
                salary_max=None,
                salary_currency=None,
                salary_interval=None,
                salary_raw=None,
                source_tags=("greenhouse",),
                labels=("ai-ml",),
                skills=("Python",),
                description_clean="Full ATS description",
                seen_sources=({"board": "ats", "apply_url": ats_url, "seen_at": now.isoformat()},),
                raw_metadata_json={"ats_type": "greenhouse"},
                expires_at=None,
                posted_at=now,
                fetched_at=now,
            )
        ],
    )
    assert res.deduped_count == 1
    assert fake_session.flushed is True
    assert existing_row.primary_board == "ats"
    assert existing_row.apply_url == ats_url
    assert existing_row.canonical_url_hash == ats_hash
    assert len(fake_session.calls) == 3
    assert "job_postings.canonical_url_hash" in fake_session.calls[2].lower()


@pytest.mark.asyncio
async def test_board_filter_includes_cross_posted_seen_sources_after_ats_upgrade() -> None:
    repo = InMemoryJobRepository()
    owner_id = uuid4()
    now = datetime.now(UTC)
    fp = compute_dedup_fingerprint(
        company="VNG Cloud",
        title="Staff AI Engineer",
        city="Ho Chi Minh City",
        work_mode="hybrid",
    )

    for board, url in (
        ("linkedin", "https://vn.linkedin.com/jobs/view/cross-1"),
        ("topdev", "https://topdev.vn/detail-jobs/cross-1"),
        ("ats", "https://boards.greenhouse.io/vng/jobs/cross-1"),
    ):
        canonical = canonicalize_job_url(url)
        await repo.upsert_job_postings(
            owner_id=owner_id,
            dedup_window_days=30,
            postings=[
                UpsertJobPostingData(
                    primary_board=board,
                    external_id=board,
                    apply_url=canonical,
                    canonical_url_hash=compute_canonical_url_hash(canonical),
                    dedup_fingerprint=fp,
                    title="Staff AI Engineer",
                    company="VNG Cloud",
                    company_normalized=normalize_company_name("VNG Cloud"),
                    location_raw="Ho Chi Minh City",
                    country="Vietnam",
                    city="Ho Chi Minh City",
                    role_category="ai_ml",
                    work_mode="hybrid",
                    seniority="staff_lead",
                    employment_type="full_time",
                    salary_min=None,
                    salary_max=None,
                    salary_currency=None,
                    salary_interval=None,
                    salary_raw=None,
                    source_tags=(),
                    labels=(),
                    skills=(),
                    description_clean="Role description",
                    seen_sources=(
                        {"board": board, "apply_url": canonical, "seen_at": now.isoformat()},
                    ),
                    raw_metadata_json={},
                    expires_at=None,
                    posted_at=now,
                    fetched_at=now,
                )
            ],
        )

    for board_filter in ("linkedin", "topdev", "ats"):
        items, total = await repo.list_job_postings(
            owner_id=owner_id,
            filters=JobPostingFilters(board=board_filter),
        )
        assert total == 1, f"Expected cross-posted ATS role for board={board_filter}"
        assert items[0].primary_board == "ats"

    none_items, none_total = await repo.list_job_postings(
        owner_id=owner_id,
        filters=JobPostingFilters(board="indeed"),
    )
    assert none_total == 0
    assert none_items == []


@pytest.mark.asyncio
async def test_sql_job_repository_board_filter_checks_primary_board_and_seen_sources() -> None:
    owner_id = uuid4()
    compiled_sql: list[str] = []

    def _on_execute(stmt: Any) -> _FakeResult:
        compiled_sql.append(_compile_pg(stmt))
        return _FakeResult(scalar_value=0, all_rows=[])

    repo = SqlJobRepository(lambda: _FakeAsyncSession(_on_execute))  # type: ignore[arg-type]
    await repo.list_job_postings(
        owner_id=owner_id,
        filters=JobPostingFilters(board="linkedin"),
    )
    assert len(compiled_sql) == 2
    list_sql = compiled_sql[1].lower()
    where_clause = list_sql.split("where ", 1)[1]
    assert "job_postings.primary_board" in where_clause
    assert "job_postings.seen_sources @>" in where_clause
