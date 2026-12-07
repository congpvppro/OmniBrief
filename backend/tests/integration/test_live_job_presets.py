"""Opt-in live integration tests verifying `STARTER_ATS_PRESETS` remain reachable."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.modules.jobs.adapters.ats_adapter import AtsJobSourceAdapter
from app.modules.jobs.domain import STARTER_ATS_PRESETS
from app.modules.jobs.ports import JobWatchRecord

_RUN_LIVE_JOB_TESTS = os.getenv("RUN_LIVE_JOB_TESTS") == "1"

pytestmark = pytest.mark.skipif(
    not _RUN_LIVE_JOB_TESTS,
    reason="Set RUN_LIVE_JOB_TESTS=1 to probe live starter ATS preset URLs",
)


@pytest.mark.asyncio
async def test_live_starter_ats_presets_fetch_candidates() -> None:
    """Verify every starter ATS preset resolves to an active company board (`TEST-09`)."""
    adapter = AtsJobSourceAdapter(timeout_seconds=25.0)
    now = datetime.now(UTC)

    for preset in STARTER_ATS_PRESETS:
        watch = JobWatchRecord(
            id=uuid4(),
            owner_id=uuid4(),
            name=f"Live smoke {preset.company}",
            keywords=(),
            location=None,
            country="Global",
            include_remote=True,
            enabled_boards=("ats",),
            ats_urls=(preset.ats_url,),
            results_per_board=5,
            max_age_days=21,
            is_enabled=True,
            last_scanned_at=None,
            created_at=now,
            updated_at=now,
        )
        result = await adapter.fetch(watch=watch, results_limit=5)
        assert result.error is None, f"{preset.id} ({preset.ats_url}) failed: {result.error}"
        assert len(result.candidates) >= 1, f"{preset.id} ({preset.ats_url}) returned 0 candidates"
