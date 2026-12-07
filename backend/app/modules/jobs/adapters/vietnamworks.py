"""Track 3 Vietnam native adapter for VietnamWorks (`ms.vietnamworks.com/job-search/v1.0/search`).

Wire contract (`TEST-09`): VietnamWorks v1.0 search POST endpoint accepts
`{"query", "filter", "ranges", "order", "hitsPerPage", "page"}` and returns
`{"meta": {"code": 200}, "data": [{"jobId", "jobTitle", "companyName", "jobUrl", "alias",
"prettySalary", "salaryMin", "salaryMax", "salaryCurrency", "workingLocations", "jobLevel",
"jobLevelVI", "typeWorkingId", "workingType", "skills", "industriesV3", "jobDescription",
"jobRequirement", "approvedOn", "expiredOn", "isRemote", "workplaceType"}]}`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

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

_VNW_SEARCH_API = "https://ms.vietnamworks.com/job-search/v1.0/search"
_TYPE_WORKING_ID_MAP = {
    1: "full_time",
    2: "part_time",
    3: "internship",
    4: "contract",
}


def _extract_location(item: Mapping[str, object]) -> str | None:
    locations = item.get("workingLocations")
    if isinstance(locations, list):
        parts: list[str] = []
        for entry in locations:
            if not isinstance(entry, Mapping):
                continue
            addr = entry.get("address")
            city = entry.get("cityName") or entry.get("cityNameVI")
            if isinstance(city, str) and city.strip():
                parts.append(city.strip())
            elif isinstance(addr, str) and addr.strip():
                parts.append(addr.strip())
        if parts:
            return ", ".join(dict.fromkeys(parts))
    raw_loc = item.get("location")
    if isinstance(raw_loc, str) and raw_loc.strip():
        return raw_loc.strip()
    return None


def _extract_source_tags(item: Mapping[str, object]) -> tuple[str, ...]:
    tags: list[str] = []
    raw_skills = item.get("skills")
    if isinstance(raw_skills, list):
        for entry in raw_skills:
            if isinstance(entry, str) and entry.strip():
                tags.append(entry.strip())
            elif isinstance(entry, Mapping):
                name = entry.get("skillName") or entry.get("name")
                if isinstance(name, str) and name.strip():
                    tags.append(name.strip())

    for key in ("industriesV3", "industries", "groupJobFunctionsV3"):
        raw_ind = item.get(key)
        if isinstance(raw_ind, list):
            for entry in raw_ind:
                if isinstance(entry, Mapping):
                    name = (
                        entry.get("industryV3Name")
                        or entry.get("industryName")
                        or entry.get("groupJobFunctionV3Name")
                        or entry.get("name")
                    )
                    if isinstance(name, str) and name.strip():
                        tags.append(name.strip())

    for key in ("jobLevel", "workingType", "workplaceType"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            tags.append(val.strip())

    return tuple(dict.fromkeys(tags))


class VietnamWorksAdapter:
    """Bounded `JobSourceAdapter` querying VietnamWorks' public job search API."""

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
        return "vietnamworks"

    async def _fetch_query(self, *, keyword: str, limit: int) -> list[dict[str, object]]:
        body = {
            "query": keyword,
            "filter": [],
            "ranges": [],
            "order": [],
            "hitsPerPage": max(5, min(limit, 50)),
            "page": 0,
            "retrieveFields": [
                "jobId",
                "jobTitle",
                "companyName",
                "jobUrl",
                "alias",
                "prettySalary",
                "salaryMin",
                "salaryMax",
                "salaryCurrency",
                "workingLocations",
                "jobLevel",
                "jobLevelVI",
                "typeWorkingId",
                "workingType",
                "skills",
                "industriesV3",
                "jobDescription",
                "jobRequirement",
                "approvedOn",
                "expiredOn",
                "isRemote",
                "workplaceType",
            ],
        }
        response = await http_request_with_retries(
            self._client,
            "POST",
            _VNW_SEARCH_API,
            timeout_seconds=self._timeout_seconds,
            max_retries=self._max_retries,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            json_body=body,
            host_resolver=self._host_resolver,
        )
        try:
            payload: object = response.json()
        except (ValueError, json.JSONDecodeError) as exc:
            raise JobBoardHttpError(
                f"VietnamWorks returned invalid JSON ({type(exc).__name__})."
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
        """Query VietnamWorks search API and normalize bilingual listings."""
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
                errors.append(f"vietnamworks error: {exc}")
            except Exception as exc:  # noqa: BLE001 - isolate board failures
                errors.append(f"vietnamworks error ({type(exc).__name__}): {exc}")

        if not raw_items and errors:
            return BoardFetchResult(
                board="vietnamworks",
                candidates=(),
                board_scan_complete=False,
                error=errors[0],
            )

        candidates: list[RawJobCandidate] = []
        seen_urls: set[str] = set()
        for item in raw_items:
            job_id = item.get("jobId")
            alias = item.get("alias")
            constructed_url = (
                f"https://www.vietnamworks.com/{str(alias).strip()}-{job_id}-jv"
                if isinstance(alias, str) and alias.strip() and job_id is not None
                else None
            )
            apply_url = await pick_safe_apply_url(
                (
                    str(item.get("jobUrl")) if item.get("jobUrl") else None,
                    str(item.get("url")) if item.get("url") else None,
                    constructed_url,
                ),
                host_resolver=self._host_resolver,
            )
            if not apply_url or apply_url in seen_urls:
                continue

            title = str(item.get("jobTitle") or item.get("title") or "").strip()
            if not title:
                continue
            seen_urls.add(apply_url)

            company = str(item.get("companyName") or "Unknown Company").strip() or "Unknown Company"
            salary_min = coerce_positive_float(item.get("salaryMin"))
            salary_max = coerce_positive_float(item.get("salaryMax"))
            raw_cur = item.get("salaryCurrency")
            salary_currency = (
                str(raw_cur).strip().upper()
                if isinstance(raw_cur, str) and raw_cur.strip() and (salary_min or salary_max)
                else None
            )
            pretty_salary = item.get("prettySalary") or item.get("salary")
            salary_raw = (
                str(pretty_salary).strip()
                if isinstance(pretty_salary, str) and pretty_salary.strip()
                else None
            )

            raw_is_remote = item.get("isRemote")
            is_remote: bool | None = raw_is_remote if isinstance(raw_is_remote, bool) else None
            workplace = (
                str(item.get("workplaceType")).strip() if item.get("workplaceType") else None
            )
            level_raw = str(item.get("jobLevel") or item.get("jobLevelVI") or "").strip() or None
            working_type = str(item.get("workingType")).strip() if item.get("workingType") else None
            native_emp = map_vn_employment_type(working_type)
            type_working_id = item.get("typeWorkingId")
            if (
                native_emp is None
                and isinstance(type_working_id, int)
                and not isinstance(type_working_id, bool)
            ):
                native_emp = _TYPE_WORKING_ID_MAP.get(type_working_id)

            posted_at = parse_utc_datetime(
                item.get("approvedOn") or item.get("publishedDate") or item.get("createdOn")
            )
            expires_at = parse_utc_datetime(
                item.get("expiredOn") or item.get("expiredDate") or item.get("deadline")
            )

            description_raw = join_description_sections(
                item.get("jobDescription"),
                item.get("jobRequirement"),
                item.get("benefits"),
            )

            candidates.append(
                RawJobCandidate(
                    board="vietnamworks",
                    external_id=str(job_id) if job_id is not None else None,
                    apply_url=apply_url,
                    title=title,
                    company=company,
                    location_raw=_extract_location(item),
                    country="Vietnam",
                    description_raw=description_raw,
                    posted_at=posted_at,
                    expires_at=expires_at,
                    salary_raw=salary_raw,
                    salary_min_amount=salary_min,
                    salary_max_amount=salary_max,
                    salary_currency=salary_currency,
                    salary_interval="monthly" if (salary_min or salary_max) else None,
                    source_tags=_extract_source_tags(item),
                    native_work_mode=map_vn_work_mode(workplace, is_remote=is_remote),
                    native_seniority=map_vn_seniority(level_raw),
                    native_employment_type=native_emp,
                    is_remote=is_remote,
                    raw_metadata={
                        "board": "vietnamworks",
                        "job_level": level_raw,
                        "workplace_type": workplace,
                        "expired_on": expires_at.isoformat() if expires_at else None,
                    },
                )
            )
            if len(candidates) >= results_limit:
                break

        return BoardFetchResult(
            board="vietnamworks",
            candidates=tuple(candidates),
            board_scan_complete=False,
            error=errors[0] if errors and not candidates else None,
        )
