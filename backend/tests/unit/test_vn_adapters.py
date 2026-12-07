"""Unit tests for Track 3 Vietnam native adapters (TopDev, VietnamWorks, ITViec)."""

from __future__ import annotations

import ast
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

from app.infrastructure.browser.playwright_runner import BrowserFetchResult
from app.modules.jobs.adapters.itviec import ItViecAdapter
from app.modules.jobs.adapters.topdev import TopDevAdapter
from app.modules.jobs.adapters.vietnamworks import VietnamWorksAdapter
from app.modules.jobs.ports import JobWatchRecord


async def _public_host_resolver(hostname: str) -> list[str]:
    if hostname in {"localhost", "127.0.0.1", "internal.local"}:
        return ["127.0.0.1"]
    return ["93.184.216.34"]


def _make_watch(*, keywords: tuple[str, ...] = ("AI Engineer",)) -> JobWatchRecord:
    now = datetime.now(UTC)
    return JobWatchRecord(
        id=uuid4(),
        owner_id=uuid4(),
        name="VN Tech Scout",
        keywords=keywords,
        location="Ho Chi Minh City",
        country="Vietnam",
        include_remote=True,
        enabled_boards=("topdev", "vietnamworks", "itviec"),
        ats_urls=(),
        results_per_board=20,
        max_age_days=21,
        is_enabled=True,
        last_scanned_at=None,
        created_at=now,
        updated_at=now,
    )


class _FakeBrowserFetcher:
    def __init__(self, html: str, *, status_code: int = 200) -> None:
        self._html = html
        self._status_code = status_code
        self.calls: list[str] = []

    async def fetch_page(
        self,
        url: str,
        *,
        cookies: Sequence[Mapping[str, object]] = (),
        wait_selector: str | None = None,
        scroll_steps: int = 0,
    ) -> BrowserFetchResult:
        _ = (cookies, wait_selector, scroll_steps)
        self.calls.append(url)
        return BrowserFetchResult(
            url=url,
            final_url=url,
            status_code=self._status_code,
            html=self._html,
            text="",
        )

    async def aclose(self) -> None:
        return None


def test_jobs_adapters_do_not_call_raw_asyncio_sleep() -> None:
    adapters_dir = Path(__file__).resolve().parents[2] / "app" / "modules" / "jobs" / "adapters"
    violations: list[str] = []
    for path in sorted(adapters_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "sleep"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "asyncio"
            ):
                violations.append(f"{path.name}:{node.lineno}")
    assert violations == [], (
        f"Adapters must use sleep_backoff, never raw asyncio.sleep: {violations}"
    )


@pytest.mark.asyncio
async def test_topdev_adapter_parses_fixture_retries_429_and_drops_ssrf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backoff_calls: list[tuple[int, str | None]] = []

    async def fake_sleep_backoff(attempt: int, retry_after: str | None) -> None:
        backoff_calls.append((attempt, retry_after))

    monkeypatch.setattr("app.modules.jobs.adapters.common.sleep_backoff", fake_sleep_backoff)

    topdev_payload = {
        "data": [
            {
                "id": 2039412,
                "title": "Senior AI / LLM Engineer",
                "company": {"display_name": "VNG Cloud", "slug": "vng-cloud"},
                "detail_url": "https://topdev.vn/detail-jobs/senior-ai-llm-engineer-2039412",
                "salary": {
                    "is_negotiable": 0,
                    "min": 35000000,
                    "max": 55000000,
                    "currency": "VND",
                    "value": "35 - 55 triệu VND",
                },
                "addresses": {
                    "address_region_list": "Ho Chi Minh",
                    "full_addresses": ["Quận 7, Hồ Chí Minh"],
                },
                "job_levels_str": "Senior",
                "job_types_str": "Fulltime",
                "working_type": "Hybrid",
                "skills_arr": ["Python", "PyTorch", "RAG"],
                "description": "<p>Phát triển hệ thống <strong>LLM</strong>.</p>",
                "requirements": "<ul><li>3+ years Python &amp; PyTorch</li></ul>",
                "benefits": "<p>13th month salary</p>",
                "published": {"date": "2026-12-05 10:00:00", "since": "2 days ago"},
                "expired_at": "2026-12-31T23:59:59+07:00",
            },
            {
                "id": 999999,
                "title": "SSRF Trap Role",
                "company": {"display_name": "Evil"},
                "detail_url": "http://127.0.0.1:8000/internal",
                "description": "Must be dropped.",
            },
        ],
        "meta": {"current_page": 1, "last_page": 1, "total": 2},
    }

    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.url.host == "api.topdev.vn"
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json=topdev_payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = TopDevAdapter(
            http_client=client,
            timeout_seconds=5.0,
            max_retries=2,
            host_resolver=_public_host_resolver,
        )
        result = await adapter.fetch(watch=_make_watch(), results_limit=10)

    assert attempts == 2
    assert backoff_calls == [(0, "1")]
    assert result.board == "topdev"
    assert result.error is None
    assert len(result.candidates) == 1

    cand = result.candidates[0]
    assert cand.external_id == "2039412"
    assert cand.apply_url == "https://topdev.vn/detail-jobs/senior-ai-llm-engineer-2039412"
    assert cand.company == "VNG Cloud"
    assert cand.salary_min_amount == 35_000_000
    assert cand.salary_max_amount == 55_000_000
    assert cand.salary_currency == "VND"
    assert cand.salary_raw == "35 - 55 triệu VND"
    assert cand.native_work_mode == "hybrid"
    assert cand.native_seniority == "senior"
    assert cand.native_employment_type == "full_time"
    assert cand.expires_at == datetime(2026, 12, 31, 16, 59, 59, tzinfo=UTC)
    assert "PyTorch" in cand.source_tags
    assert "RAG" in cand.source_tags
    assert "Phát triển hệ thống" in cand.description_raw
    assert "13th month salary" in cand.description_raw


@pytest.mark.asyncio
async def test_vietnamworks_adapter_posts_search_payload_and_parses_bilingual_fields() -> None:
    vnw_payload = {
        "meta": {"code": 200, "message": "OK"},
        "data": [
            {
                "jobId": 1829340,
                "jobTitle": "Kỹ sư AI / Machine Learning",
                "companyName": "FPT Software",
                "jobUrl": "https://www.vietnamworks.com/ky-su-ai-machine-learning-1829340-jv",
                "prettySalary": "30 - 50 triệu VND",
                "salaryMin": 30000000,
                "salaryMax": 50000000,
                "salaryCurrency": "VND",
                "workingLocations": [
                    {
                        "cityName": "Ho Chi Minh",
                        "cityNameVI": "Hồ Chí Minh",
                        "address": "Quận 9, TP.HCM",
                    }
                ],
                "jobLevel": "Experienced (non-manager)",
                "jobLevelVI": "Nhân viên",
                "typeWorkingId": 1,
                "workingType": "Full-time",
                "skills": [{"skillName": "Python"}, {"skillName": "FastAPI"}],
                "industriesV3": [{"industryV3Name": "IT - Software"}],
                "jobDescription": "<p>Xây dựng hệ thống AI Agents.</p>",
                "jobRequirement": "<p>Thành thạo Python, FastAPI.</p>",
                "approvedOn": "2026-12-04T08:00:00+07:00",
                "expiredOn": "2026-12-30T16:59:59+00:00",
                "isRemote": False,
                "workplaceType": "Hybrid",
            },
            {
                "jobId": 1829341,
                "jobTitle": "Backend Engineer",
                "companyName": "VN Pay",
                "alias": "backend-engineer",
                "prettySalary": "Thương lượng",
                "salaryMin": 0,
                "salaryMax": 0,
                "workingLocations": [{"cityName": "Ha Noi"}],
                "jobLevel": "Junior",
                "workingType": "Full-time",
                "skills": ["Go", "PostgreSQL"],
                "jobDescription": "<p>High throughput payments.</p>",
                "expiredOn": "2027-01-15T00:00:00Z",
                "isRemote": True,
            },
        ],
    }

    captured_body: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.host == "ms.vietnamworks.com"
        nonlocal captured_body
        captured_body = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json=vnw_payload)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        adapter = VietnamWorksAdapter(
            http_client=client,
            timeout_seconds=5.0,
            max_retries=1,
            host_resolver=_public_host_resolver,
        )
        result = await adapter.fetch(watch=_make_watch(), results_limit=10)

    assert captured_body.get("query") == "AI Engineer"
    assert result.board == "vietnamworks"
    assert result.error is None
    assert len(result.candidates) == 2

    first = result.candidates[0]
    assert first.external_id == "1829340"
    assert first.apply_url == "https://www.vietnamworks.com/ky-su-ai-machine-learning-1829340-jv"
    assert first.salary_min_amount == 30_000_000
    assert first.salary_max_amount == 50_000_000
    assert first.salary_currency == "VND"
    assert first.native_work_mode == "hybrid"
    assert first.native_employment_type == "full_time"
    assert first.expires_at == datetime(2026, 12, 30, 16, 59, 59, tzinfo=UTC)
    assert "Python" in first.source_tags
    assert "IT - Software" in first.source_tags
    assert "Xây dựng hệ thống AI Agents" in first.description_raw
    assert "Thành thạo Python" in first.description_raw

    second = result.candidates[1]
    assert second.apply_url == "https://www.vietnamworks.com/backend-engineer-1829341-jv"
    assert second.salary_min_amount is None
    assert second.salary_max_amount is None
    assert second.salary_raw == "Thương lượng"
    assert second.native_work_mode == "remote"
    assert second.native_seniority == "junior"


ITVIEC_HTML_FIXTURE = """
<!doctype html>
<html>
<head>
  <script type="application/ld+json">
  {
    "@context": "https://schema.org",
    "@type": "ItemList",
    "itemListElement": [
      {
        "@type": "JobPosting",
        "title": "Senior Python AI Engineer",
        "url": "https://itviec.com/it-jobs/senior-python-ai-engineer-nab-1001",
        "datePosted": "2026-12-05T09:00:00Z",
        "validThrough": "2026-12-28T23:59:59Z",
        "hiringOrganization": {"@type": "Organization", "name": "NAB Innovation Centre"}
      }
    ]
  }
  </script>
</head>
<body>
  <div class="job-card" data-job-id="1001" data-expires-at="2026-12-28T23:59:59Z">
    <h3 class="imy-3 text-break">
      <a href="/it-jobs/senior-python-ai-engineer-nab-1001">Senior Python AI Engineer</a>
    </h3>
    <div class="company-name">NAB Innovation Centre</div>
    <div class="salary">$2,500 - $4,000</div>
    <div class="working-place">Hybrid · Ho Chi Minh</div>
    <div class="tag-list">
      <a class="itag">Python</a>
      <a class="itag">FastAPI</a>
      <a class="itag">LLM</a>
    </div>
    <div class="job-description">Build enterprise generative AI workflows.</div>
  </div>
</body>
</html>
"""


@pytest.mark.asyncio
async def test_itviec_adapter_extracts_html_and_uses_playwright_fallback_when_enabled() -> None:
    # 1. Direct HTTP extraction works cleanly without invoking Playwright.
    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "itviec.com"
        return httpx.Response(200, text=ITVIEC_HTML_FIXTURE)

    browser_unused = _FakeBrowserFetcher(ITVIEC_HTML_FIXTURE)
    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
        adapter = ItViecAdapter(
            http_client=client,
            timeout_seconds=5.0,
            max_retries=0,
            browser_fetcher=browser_unused,
            host_resolver=_public_host_resolver,
        )
        result = await adapter.fetch(watch=_make_watch(), results_limit=10)

    assert browser_unused.calls == []
    assert result.board == "itviec"
    assert result.error is None
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert cand.apply_url == "https://itviec.com/it-jobs/senior-python-ai-engineer-nab-1001"
    assert cand.company == "NAB Innovation Centre"
    assert cand.salary_raw == "$2,500 - $4,000"
    assert cand.native_work_mode == "hybrid"
    assert cand.expires_at == datetime(2026, 12, 28, 23, 59, 59, tzinfo=UTC)
    assert set(cand.source_tags) >= {"Python", "FastAPI", "LLM"}

    # 2. HTTP 403 triggers Playwright fallback when browser_fetcher is configured.
    def blocked_handler(request: httpx.Request) -> httpx.Response:
        _ = request
        return httpx.Response(403, text="Just a moment... Cloudflare")

    browser_fallback = _FakeBrowserFetcher(ITVIEC_HTML_FIXTURE)
    async with httpx.AsyncClient(transport=httpx.MockTransport(blocked_handler)) as client:
        adapter_fb = ItViecAdapter(
            http_client=client,
            timeout_seconds=5.0,
            max_retries=0,
            browser_fetcher=browser_fallback,
            host_resolver=_public_host_resolver,
        )
        fb_result = await adapter_fb.fetch(watch=_make_watch(), results_limit=10)

    assert len(browser_fallback.calls) == 1
    assert fb_result.error is None
    assert len(fb_result.candidates) == 1

    # 3. HTTP 403 with browser_fetcher=None (APP_JOBS_PLAYWRIGHT_VN_FALLBACK=false) reports error.
    async with httpx.AsyncClient(transport=httpx.MockTransport(blocked_handler)) as client:
        adapter_no_fb = ItViecAdapter(
            http_client=client,
            timeout_seconds=5.0,
            max_retries=0,
            browser_fetcher=None,
            host_resolver=_public_host_resolver,
        )
        err_result = await adapter_no_fb.fetch(watch=_make_watch(), results_limit=10)

    assert err_result.candidates == ()
    assert err_result.error is not None
    assert "403" in err_result.error
