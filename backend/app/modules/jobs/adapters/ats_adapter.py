"""Track 2 direct company ATS adapter (`ats-scrapers` wrapper with SSRF validation)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

from ats_scrapers import Job, get_scraper_for_url
from ats_scrapers.exceptions import ATSScrapersError

from app.infrastructure.http_safety import (
    HostResolver,
    UnsafeOutboundUrlError,
    validate_outbound_url,
)
from app.modules.jobs.domain import canonicalize_job_url
from app.modules.jobs.ports import BoardFetchResult, JobWatchRecord, RawJobCandidate


class AtsScraperProtocol(Protocol):
    """Minimal scraper contract returned by `ats_scrapers.get_scraper_for_url`."""

    def fetch(self) -> list[Job]: ...


AtsScraperFactory = Callable[..., AtsScraperProtocol]


def _default_scraper_factory(url: str, **kwargs: object) -> AtsScraperProtocol:
    return get_scraper_for_url(url, **kwargs)


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _map_work_mode(workplace_type: str | None, is_remote: bool | None) -> str | None:
    if workplace_type == "remote":
        return "remote"
    if workplace_type == "hybrid":
        return "hybrid"
    if workplace_type == "onsite":
        return "onsite"
    if workplace_type == "onsite_or_remote":
        return "remote" if is_remote is True else "hybrid"
    if is_remote is True:
        return "remote"
    return None


def _map_employment_type(
    employment_type: str | None,
    engagement_type: str | None,
) -> str | None:
    if employment_type == "FULL_TIME":
        return "full_time"
    if employment_type == "PART_TIME":
        return "part_time"
    if employment_type in {"CONTRACT", "TEMPORARY"}:
        return "contract"
    if employment_type == "INTERN":
        return "internship"

    if engagement_type == "permanent":
        return "full_time"
    if engagement_type in {"fixed_term", "independent_contractor", "temporary"}:
        return "contract"
    if engagement_type in {"internship", "apprenticeship"}:
        return "internship"
    return None


def _extract_location(job: Job) -> tuple[str | None, str | None, str | None]:
    location_raw = job.location.strip() if job.location and job.location.strip() else None
    city: str | None = None
    country: str | None = job.country_iso.strip() if job.country_iso else None

    if job.locations:
        if location_raw is None:
            labels = [loc.label.strip() for loc in job.locations if loc.label.strip()]
            if labels:
                location_raw = " | ".join(labels)
        first = job.locations[0]
        if first.city and first.city.strip():
            city = first.city.strip()
        if country is None and first.country_iso:
            country = first.country_iso.strip()

    return location_raw, city, country


def _extract_salary(
    job: Job,
) -> tuple[float | None, float | None, str | None, str | None, str | None]:
    s_min = job.salary_min
    s_max = job.salary_max
    currency = job.salary_currency
    period = job.salary_period
    summary = job.salary_summary

    if s_min is None and s_max is None and job.compensation_components:
        preferred = next(
            (
                comp
                for comp in job.compensation_components
                if comp.kind == "base_salary"
                and (comp.minimum is not None or comp.maximum is not None)
            ),
            None,
        )
        if preferred is None:
            preferred = next(
                (
                    comp
                    for comp in job.compensation_components
                    if comp.minimum is not None or comp.maximum is not None
                ),
                None,
            )
        if preferred is not None:
            s_min = preferred.minimum
            s_max = preferred.maximum
            currency = currency or preferred.currency
            period = period or preferred.period
            summary = summary or preferred.summary

    return s_min, s_max, currency, period, summary


def _extract_source_tags(job: Job) -> tuple[str, ...]:
    raw_tags: list[str] = [job.ats_type.value]
    for val in (
        job.department,
        job.team,
        job.job_category,
        job.commitment,
        job.workplace_type,
    ):
        if val and val.strip():
            raw_tags.append(val.strip())
    if job.skill_requirements:
        for req in job.skill_requirements:
            if req.label and req.label.strip():
                raw_tags.append(req.label.strip())
    return tuple(dict.fromkeys(raw_tags))


def _matches_watch_keywords(candidate: RawJobCandidate, keywords: Sequence[str]) -> bool:
    if not keywords:
        return True
    haystack = f"{candidate.title} {' '.join(candidate.source_tags)}".lower()
    return any(kw.strip().lower() in haystack for kw in keywords if kw.strip())


class AtsJobSourceAdapter:
    """Bounded `JobSourceAdapter` wrapping `ats-scrapers` with outbound SSRF validation."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 25.0,
        proxies: Sequence[str] = (),
        scraper_factory: AtsScraperFactory | None = None,
        host_resolver: HostResolver | None = None,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        cleaned_proxies = [p.strip() for p in proxies if p.strip()]
        self._proxy: str | None = cleaned_proxies[0] if cleaned_proxies else None
        self._scraper_factory: AtsScraperFactory = (
            scraper_factory if scraper_factory is not None else _default_scraper_factory
        )
        self._host_resolver = host_resolver

    @property
    def board_name(self) -> str:
        return "ats"

    async def _pick_safe_apply_url(self, job: Job) -> str | None:
        raw_candidates: list[str] = []
        if job.apply_url is not None:
            raw_candidates.append(str(job.apply_url))
        raw_candidates.append(str(job.url))

        for raw_url in raw_candidates:
            trimmed = raw_url.strip()
            if not trimmed:
                continue
            try:
                return await validate_outbound_url(trimmed, host_resolver=self._host_resolver)
            except UnsafeOutboundUrlError:
                continue
        return None

    async def _scrape_single_board(
        self,
        raw_ats_url: str,
        *,
        watch: JobWatchRecord,
        results_limit: int,
        seen_apply_urls: set[str],
    ) -> tuple[str | None, list[RawJobCandidate], str | None]:
        try:
            validated_url = await validate_outbound_url(
                raw_ats_url,
                host_resolver=self._host_resolver,
            )
            canonical_ats_url = canonicalize_job_url(validated_url)
        except (UnsafeOutboundUrlError, ValueError) as exc:
            return None, [], f"ats ({raw_ats_url}) blocked by outbound safety policy: {exc}"

        try:
            scraper = self._scraper_factory(
                validated_url,
                timeout=self._timeout_seconds,
                include_descriptions=True,
                proxy=self._proxy,
            )
            jobs = await asyncio.wait_for(
                asyncio.to_thread(scraper.fetch),
                timeout=self._timeout_seconds,
            )
        except TimeoutError:
            return (
                None,
                [],
                f"ats ({canonical_ats_url}) timed out after {self._timeout_seconds}s",
            )
        except ATSScrapersError as exc:
            return None, [], f"ats ({canonical_ats_url}) error ({type(exc).__name__}): {exc}"
        except Exception as exc:  # noqa: BLE001 - isolate upstream scraper failures per board
            return None, [], f"ats ({canonical_ats_url}) error ({type(exc).__name__}): {exc}"

        board_candidates: list[RawJobCandidate] = []
        for job in jobs:
            apply_url = await self._pick_safe_apply_url(job)
            if not apply_url or apply_url in seen_apply_urls:
                continue
            title = job.title.strip()
            company = job.company.strip() or "Unknown Company"
            if not title:
                continue
            seen_apply_urls.add(apply_url)

            location_raw, city, country = _extract_location(job)
            s_min, s_max, currency, period, summary = _extract_salary(job)
            posted_at = _ensure_utc(job.posted_at or job.source_created_at or job.source_updated_at)
            expires_at = _ensure_utc(job.application_deadline)
            raw_meta: dict[str, Any] = {
                "ats_type": job.ats_type.value,
                "ats_board_url": canonical_ats_url,
                "global_id": job.global_id,
                "department": job.department,
                "team": job.team,
                "requisition_id": job.requisition_id,
            }
            if job.raw:
                raw_meta["ats_raw"] = dict(job.raw)

            board_candidates.append(
                RawJobCandidate(
                    board="ats",
                    external_id=job.ats_id or job.global_id,
                    apply_url=apply_url,
                    title=title,
                    company=company,
                    location_raw=location_raw,
                    country=country,
                    city=city,
                    description_raw=job.description or "",
                    posted_at=posted_at,
                    expires_at=expires_at,
                    salary_raw=summary,
                    salary_min_amount=s_min,
                    salary_max_amount=s_max,
                    salary_currency=currency,
                    salary_interval=period,
                    source_tags=_extract_source_tags(job),
                    native_work_mode=_map_work_mode(job.workplace_type, job.is_remote),
                    native_employment_type=_map_employment_type(
                        job.employment_type, job.engagement_type
                    ),
                    is_remote=job.is_remote,
                    ats_board_url=canonical_ats_url,
                    raw_metadata=raw_meta,
                )
            )

        was_truncated = len(board_candidates) > results_limit
        if was_truncated:
            board_candidates.sort(
                key=lambda cand: 0 if _matches_watch_keywords(cand, watch.keywords) else 1
            )
            board_candidates = board_candidates[:results_limit]
            return None, board_candidates, None

        return canonical_ats_url, board_candidates, None

    async def fetch(
        self,
        *,
        watch: JobWatchRecord,
        results_limit: int,
    ) -> BoardFetchResult:
        """Fetch openings across all configured ATS company URLs with SSRF isolation."""
        raw_urls = [u.strip() for u in watch.ats_urls if u and u.strip()]
        if not raw_urls:
            return BoardFetchResult(
                board="ats",
                candidates=(),
                board_scan_complete=False,
                completed_ats_urls=(),
                error=None,
            )

        all_candidates: list[RawJobCandidate] = []
        completed_urls: list[str] = []
        errors: list[str] = []
        seen_apply_urls: set[str] = set()
        effective_limit = max(1, results_limit)

        for raw_url in raw_urls:
            completed_url, cands, err = await self._scrape_single_board(
                raw_url,
                watch=watch,
                results_limit=effective_limit,
                seen_apply_urls=seen_apply_urls,
            )
            all_candidates.extend(cands)
            if completed_url is not None:
                completed_urls.append(completed_url)
            if err is not None:
                errors.append(err)

        return BoardFetchResult(
            board="ats",
            candidates=tuple(all_candidates),
            board_scan_complete=bool(completed_urls),
            completed_ats_urls=tuple(completed_urls),
            error="; ".join(errors) if errors else None,
        )
