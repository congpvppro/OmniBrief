"""Track 1 JobSpy ingestion adapter (`linkedin`, `indeed`) with bounded thread execution."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, Literal

from jobspy import scrape_jobs

from app.infrastructure.http_safety import (
    HostResolver,
    UnsafeOutboundUrlError,
    validate_outbound_url,
)
from app.modules.jobs.ports import BoardFetchResult, JobWatchRecord, RawJobCandidate

JobSpySite = Literal["linkedin", "indeed"]
ScrapeJobsCallable = Callable[..., Any]


def _is_nan_or_none(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    return str(value).strip().lower() in {"", "nan", "none", "<na>", "nat"}


def _clean_str(value: object) -> str | None:
    if _is_nan_or_none(value):
        return None
    text = str(value).strip()
    return text if text else None


def _clean_float(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return None if math.isnan(num) else num
    try:
        num = float(str(value).strip())
        return None if math.isnan(num) else num
    except ValueError:
        return None


def _clean_bool(value: object) -> bool | None:
    if _is_nan_or_none(value):
        return None
    if isinstance(value, bool):
        return value
    lowered = str(value).strip().lower()
    if lowered in {"true", "1", "yes"}:
        return True
    if lowered in {"false", "0", "no"}:
        return False
    return None


def _parse_posted_at(value: object) -> datetime | None:
    if _is_nan_or_none(value):
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    raw = str(value).strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    except ValueError:
        return None


def _map_native_work_mode(
    work_from_home_type: str | None,
    is_remote: bool | None,
) -> str | None:
    if work_from_home_type:
        lowered = work_from_home_type.strip().lower()
        if "remote" in lowered:
            return "remote"
        if "hybrid" in lowered:
            return "hybrid"
        if "on-site" in lowered or "onsite" in lowered or "office" in lowered:
            return "onsite"
    if is_remote is True:
        return "remote"
    return None


def _map_native_seniority(job_level: str | None) -> str | None:
    if not job_level:
        return None
    lowered = job_level.strip().lower()
    if "intern" in lowered:
        return "intern"
    if "entry" in lowered or "junior" in lowered or "associate" in lowered:
        return "junior"
    if "mid-senior" in lowered or "senior" in lowered:
        return "senior"
    if "director" in lowered or "executive" in lowered or "lead" in lowered or "staff" in lowered:
        return "staff_lead"
    if "mid" in lowered:
        return "mid"
    return None


def _map_native_employment_type(job_type: str | None) -> str | None:
    if not job_type:
        return None
    lowered = job_type.strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    if "fulltime" in lowered:
        return "full_time"
    if "parttime" in lowered:
        return "part_time"
    if "contract" in lowered or "temporary" in lowered:
        return "contract"
    if "intern" in lowered:
        return "internship"
    return None


def _extract_source_tags(row: Mapping[str, object]) -> tuple[str, ...]:
    tags: list[str] = []
    for key in ("skills", "job_function", "job_level", "job_type", "work_from_home_type"):
        raw_val = _clean_str(row.get(key))
        if not raw_val:
            continue
        if key == "skills":
            tags.extend(part.strip() for part in raw_val.split(",") if part.strip())
        else:
            tags.append(raw_val)
    return tuple(tags)


def _extract_rows(raw_result: object) -> list[dict[str, object]]:
    if raw_result is None:
        return []
    to_dict = getattr(raw_result, "to_dict", None)
    if callable(to_dict):
        records = to_dict(orient="records")
        if isinstance(records, list):
            return [dict(item) for item in records if isinstance(item, Mapping)]
    if isinstance(raw_result, Sequence) and not isinstance(raw_result, (str, bytes)):
        return [dict(item) for item in raw_result if isinstance(item, Mapping)]
    return []


class JobSpyAdapter:
    """Bounded `JobSourceAdapter` wrapping `python-jobspy` for LinkedIn & Indeed."""

    def __init__(
        self,
        *,
        site_name: JobSpySite,
        timeout_seconds: float = 25.0,
        proxies: Sequence[str] = (),
        scrape_fn: ScrapeJobsCallable | None = None,
        host_resolver: HostResolver | None = None,
    ) -> None:
        self._site_name: JobSpySite = site_name
        self._timeout_seconds = timeout_seconds
        self._proxies = [p.strip() for p in proxies if p.strip()]
        self._scrape_fn: ScrapeJobsCallable = scrape_fn if scrape_fn is not None else scrape_jobs
        self._host_resolver = host_resolver

    @property
    def board_name(self) -> str:
        return self._site_name

    async def _pick_safe_apply_url(self, row: Mapping[str, object]) -> str | None:
        candidates = (_clean_str(row.get("job_url_direct")), _clean_str(row.get("job_url")))
        for candidate_url in candidates:
            if not candidate_url:
                continue
            try:
                return await validate_outbound_url(
                    candidate_url,
                    host_resolver=self._host_resolver,
                )
            except UnsafeOutboundUrlError:
                continue
        return None

    async def _run_query(
        self,
        *,
        search_term: str,
        location: str,
        country_indeed: str,
        is_remote: bool,
        results_wanted: int,
        hours_old: int,
    ) -> list[dict[str, object]]:
        kwargs: dict[str, object] = {
            "site_name": [self._site_name],
            "search_term": search_term,
            "location": location,
            "is_remote": is_remote,
            "results_wanted": results_wanted,
            "country_indeed": country_indeed,
            "hours_old": hours_old,
            "description_format": "html",
            "linkedin_fetch_description": True,
            "fetch_description": True,
            "verbose": 0,
        }
        if self._proxies:
            kwargs["proxies"] = list(self._proxies)

        raw_df = await asyncio.wait_for(
            asyncio.to_thread(self._scrape_fn, **kwargs),
            timeout=self._timeout_seconds,
        )
        return _extract_rows(raw_df)

    async def fetch(
        self,
        *,
        watch: JobWatchRecord,
        results_limit: int,
    ) -> BoardFetchResult:
        """Query JobSpy for local/country and optional Global Remote openings."""
        keywords = [kw.strip() for kw in watch.keywords if kw.strip()][:3]
        if not keywords:
            keywords = ["Software Engineer"]

        hours_old = max(24, min(watch.max_age_days, 365) * 24)
        base_location = (watch.location or watch.country or "Vietnam").strip()
        country_indeed = (watch.country or "Vietnam").strip()

        query_specs: list[tuple[str, str, str, bool, int]] = []
        per_kw_limit = max(5, results_limit // max(1, len(keywords)))
        for kw in keywords:
            is_local_remote = base_location.lower() == "remote"
            query_specs.append((kw, base_location, country_indeed, is_local_remote, per_kw_limit))
            if watch.include_remote and not is_local_remote:
                query_specs.append((kw, "Remote", "USA", True, max(5, per_kw_limit // 2)))

        collected_rows: list[dict[str, object]] = []
        errors: list[str] = []
        for search_term, loc, c_indeed, remote_flag, limit_val in query_specs:
            try:
                rows = await self._run_query(
                    search_term=search_term,
                    location=loc,
                    country_indeed=c_indeed,
                    is_remote=remote_flag,
                    results_wanted=limit_val,
                    hours_old=hours_old,
                )
                collected_rows.extend(rows)
            except TimeoutError:
                errors.append(f"{self._site_name} query timed out after {self._timeout_seconds}s")
            except Exception as exc:  # noqa: BLE001 - isolate upstream scraper library failures
                errors.append(f"{self._site_name} error ({type(exc).__name__}): {exc}")

        if not collected_rows and errors:
            return BoardFetchResult(
                board=self._site_name,
                candidates=(),
                board_scan_complete=False,
                error=errors[0],
            )

        candidates: list[RawJobCandidate] = []
        seen_urls: set[str] = set()
        for row in collected_rows:
            apply_url = await self._pick_safe_apply_url(row)
            if not apply_url or apply_url in seen_urls:
                continue
            title = _clean_str(row.get("title"))
            company = _clean_str(row.get("company")) or "Unknown Company"
            if not title:
                continue
            seen_urls.add(apply_url)

            is_remote = _clean_bool(row.get("is_remote"))
            wfh_type = _clean_str(row.get("work_from_home_type"))
            job_level = _clean_str(row.get("job_level"))
            job_type = _clean_str(row.get("job_type"))

            candidates.append(
                RawJobCandidate(
                    board=self._site_name,
                    external_id=_clean_str(row.get("id")),
                    apply_url=apply_url,
                    title=title,
                    company=company,
                    location_raw=_clean_str(row.get("location")),
                    country=country_indeed if not is_remote else None,
                    description_raw=_clean_str(row.get("description")) or "",
                    posted_at=_parse_posted_at(row.get("date_posted")),
                    salary_min_amount=_clean_float(row.get("min_amount")),
                    salary_max_amount=_clean_float(row.get("max_amount")),
                    salary_currency=_clean_str(row.get("currency")),
                    salary_interval=_clean_str(row.get("interval")),
                    source_tags=_extract_source_tags(row),
                    native_work_mode=_map_native_work_mode(wfh_type, is_remote),
                    native_seniority=_map_native_seniority(job_level),
                    native_employment_type=_map_native_employment_type(job_type),
                    is_remote=is_remote,
                    raw_metadata={
                        "site": _clean_str(row.get("site")) or self._site_name,
                        "job_url": _clean_str(row.get("job_url")),
                        "job_url_direct": _clean_str(row.get("job_url_direct")),
                        "company_url": _clean_str(row.get("company_url")),
                    },
                )
            )
            if len(candidates) >= results_limit:
                break

        return BoardFetchResult(
            board=self._site_name,
            candidates=tuple(candidates),
            board_scan_complete=False,
            error=errors[0] if errors and not candidates else None,
        )
