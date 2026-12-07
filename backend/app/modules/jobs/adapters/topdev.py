"""Track 3 Vietnam native adapter for TopDev (`api.topdev.vn/td/v2/jobs`).

Wire contract (`TEST-09`): TopDev public v2 listings endpoint returns
`{"data": [{"id", "title", "company": {"display_name"}, "detail_url", "salary": {"min", "max",
"currency", "value"}, "addresses": {"address_region_list", "full_addresses"}, "skills_arr",
"job_levels_str", "job_types_str", "working_type", "description", "requirements", "benefits",
"published": {"date"}, "expired_at"}], "meta": {...}}`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from urllib.parse import urlencode

import httpx

from app.infrastructure.http_safety import HostResolver
from app.modules.jobs.adapters.common import (
    JobBoardHttpError,
    coerce_positive_float,
    http_request_with_retries,
    join_description_sections,
    map_vn_employment_type,
    map_vn_seniority,
    map_vn_work_mode,
    parse_utc_datetime,
    pick_safe_apply_url,
)
from app.modules.jobs.ports import BoardFetchResult, JobWatchRecord, RawJobCandidate

_TOPDEV_SEARCH_API = "https://api.topdev.vn/td/v2/jobs"


def _extract_company_name(item: Mapping[str, object]) -> str:
    company_obj = item.get("company")
    if isinstance(company_obj, Mapping):
        for key in ("display_name", "name", "tagline"):
            val = company_obj.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    if isinstance(company_obj, str) and company_obj.strip():
        return company_obj.strip()
    alt = item.get("company_name")
    if isinstance(alt, str) and alt.strip():
        return alt.strip()
    return "Unknown Company"


def _extract_location(item: Mapping[str, object]) -> str | None:
    addresses = item.get("addresses")
    if isinstance(addresses, Mapping):
        full = addresses.get("full_addresses")
        if isinstance(full, list):
            parts = [str(x).strip() for x in full if isinstance(x, str) and x.strip()]
            if parts:
                return parts[0]
        region = addresses.get("address_region_list")
        if isinstance(region, str) and region.strip():
            return region.strip()
    raw_loc = item.get("location")
    if isinstance(raw_loc, str) and raw_loc.strip():
        return raw_loc.strip()
    return None


def _extract_skills_and_tags(item: Mapping[str, object]) -> tuple[str, ...]:
    tags: list[str] = []
    for key in ("skills_arr", "skills", "job_types_arr", "job_levels_arr"):
        raw = item.get(key)
        if isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, str) and entry.strip():
                    tags.append(entry.strip())
                elif isinstance(entry, Mapping):
                    name = entry.get("name") or entry.get("title")
                    if isinstance(name, str) and name.strip():
                        tags.append(name.strip())
    for key in ("job_levels_str", "job_types_str", "contract_types_str", "working_type"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            tags.append(val.strip())
    return tuple(dict.fromkeys(tags))


class TopDevAdapter:
    """Bounded `JobSourceAdapter` querying TopDev's public JSON API."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        timeout_seconds: float = 20.0,
        max_retries: int = 2,
        host_resolver: HostResolver | None = None,
    ) -> None:
        self._client = http_client
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._host_resolver = host_resolver

    @property
    def board_name(self) -> str:
        return "topdev"

    async def _fetch_query(self, *, keyword: str, limit: int) -> list[dict[str, object]]:
        params = urlencode(
            {
                "q": keyword,
                "page": 1,
                "limit": max(5, min(limit, 50)),
                "fields[company]": "display_name,slug",
            }
        )
        url = f"{_TOPDEV_SEARCH_API}?{params}"
        response = await http_request_with_retries(
            self._client,
            "GET",
            url,
            timeout_seconds=self._timeout_seconds,
            max_retries=self._max_retries,
            headers={"Accept": "application/json"},
            host_resolver=self._host_resolver,
        )
        try:
            payload: object = response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise JobBoardHttpError(
                f"TopDev returned invalid JSON ({type(exc).__name__})."
            ) from exc

        if not isinstance(payload, Mapping):
            return []
        items = payload.get("data")
        if not isinstance(items, list):
            return []
        return [dict(item) for item in items if isinstance(item, Mapping)]

    async def fetch(
        self,
        *,
        watch: JobWatchRecord,
        results_limit: int,
    ) -> BoardFetchResult:
        """Query TopDev for watch keywords and normalize bilingual listings."""
        keywords = [kw.strip() for kw in watch.keywords if kw.strip()][:3]
        if not keywords:
            keywords = ["Software Engineer"]

        per_kw_limit = max(5, results_limit // max(1, len(keywords)))
        raw_items: list[dict[str, object]] = []
        errors: list[str] = []

        for kw in keywords:
            try:
                raw_items.extend(await self._fetch_query(keyword=kw, limit=per_kw_limit))
            except JobBoardHttpError as exc:
                errors.append(f"topdev error: {exc}")
            except Exception as exc:  # noqa: BLE001 - isolate board failures
                errors.append(f"topdev error ({type(exc).__name__}): {exc}")

        if not raw_items and errors:
            return BoardFetchResult(
                board="topdev",
                candidates=(),
                board_scan_complete=False,
                error=errors[0],
            )

        candidates: list[RawJobCandidate] = []
        seen_urls: set[str] = set()
        for item in raw_items:
            raw_slug = item.get("slug")
            fallback_slug_url = (
                f"https://topdev.vn/detail-jobs/{raw_slug.strip()}"
                if isinstance(raw_slug, str) and raw_slug.strip()
                else None
            )
            apply_url = await pick_safe_apply_url(
                (
                    str(item.get("detail_url")) if item.get("detail_url") else None,
                    str(item.get("apply_url")) if item.get("apply_url") else None,
                    str(item.get("url")) if item.get("url") else None,
                    fallback_slug_url,
                ),
                host_resolver=self._host_resolver,
            )
            if not apply_url or apply_url in seen_urls:
                continue

            title = str(item.get("title") or "").strip()
            if not title:
                continue
            seen_urls.add(apply_url)

            salary_obj = item.get("salary")
            salary_raw: str | None = None
            salary_min: float | None = None
            salary_max: float | None = None
            salary_currency: str | None = None
            if isinstance(salary_obj, Mapping):
                val = salary_obj.get("value")
                salary_raw = str(val).strip() if isinstance(val, str) and val.strip() else None
                if not salary_obj.get("is_negotiable"):
                    salary_min = coerce_positive_float(salary_obj.get("min"))
                    salary_max = coerce_positive_float(salary_obj.get("max"))
                    cur = salary_obj.get("currency")
                    if isinstance(cur, str) and cur.strip():
                        salary_currency = cur.strip().upper()
            elif isinstance(salary_obj, str) and salary_obj.strip():
                salary_raw = salary_obj.strip()

            published_obj = item.get("published")
            published_raw = (
                published_obj.get("date")
                if isinstance(published_obj, Mapping)
                else item.get("published_at") or item.get("created_at")
            )
            posted_at = parse_utc_datetime(published_raw)
            expires_at = parse_utc_datetime(
                item.get("expired_at") or item.get("expires_at") or item.get("deadline")
            )

            working_type = (
                str(item.get("working_type")).strip() if item.get("working_type") else None
            )
            level_str = (
                str(item.get("job_levels_str")).strip() if item.get("job_levels_str") else None
            )
            job_type_str = (
                str(item.get("contract_types_str") or item.get("job_types_str") or "").strip()
                or None
            )
            description_raw = join_description_sections(
                item.get("description"),
                item.get("requirements"),
                item.get("benefits"),
            )

            ext_id = item.get("id")
            candidates.append(
                RawJobCandidate(
                    board="topdev",
                    external_id=str(ext_id) if ext_id is not None else None,
                    apply_url=apply_url,
                    title=title,
                    company=_extract_company_name(item),
                    location_raw=_extract_location(item),
                    country="Vietnam",
                    description_raw=description_raw,
                    posted_at=posted_at,
                    expires_at=expires_at,
                    salary_raw=salary_raw,
                    salary_min_amount=salary_min,
                    salary_max_amount=salary_max,
                    salary_currency=salary_currency,
                    salary_interval="monthly" if salary_currency == "VND" else None,
                    source_tags=_extract_skills_and_tags(item),
                    native_work_mode=map_vn_work_mode(working_type),
                    native_seniority=map_vn_seniority(level_str),
                    native_employment_type=map_vn_employment_type(job_type_str),
                    raw_metadata={
                        "board": "topdev",
                        "working_type": working_type,
                        "job_levels_str": level_str,
                        "expired_at": expires_at.isoformat() if expires_at else None,
                    },
                )
            )
            if len(candidates) >= results_limit:
                break

        return BoardFetchResult(
            board="topdev",
            candidates=tuple(candidates),
            board_scan_complete=False,
            error=errors[0] if errors and not candidates else None,
        )
