"""Framework-free Job Scout domain invariants, presets, URL/text normalization, and dedup."""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

RoleCategory = Literal[
    "ai_ml",
    "backend",
    "fullstack",
    "frontend",
    "data",
    "devops_cloud",
    "mobile",
    "security",
    "product_design",
    "other",
]
WorkMode = Literal["remote", "hybrid", "onsite", "unknown"]
SeniorityLevel = Literal["intern", "junior", "mid", "senior", "staff_lead", "unknown"]
EmploymentType = Literal["full_time", "part_time", "contract", "internship", "unknown"]
JobPostingStatus = Literal["new", "saved", "applied", "ignored"]
JobSyncTriggerType = Literal["manual", "onboarding", "scheduled"]
JobSyncStatus = Literal["running", "completed", "partial", "failed"]
SalaryInterval = Literal["yearly", "monthly", "weekly", "hourly"]

ROLE_CATEGORIES: tuple[RoleCategory, ...] = (
    "ai_ml",
    "backend",
    "fullstack",
    "frontend",
    "data",
    "devops_cloud",
    "mobile",
    "security",
    "product_design",
    "other",
)
WORK_MODES: tuple[WorkMode, ...] = ("remote", "hybrid", "onsite", "unknown")
SENIORITY_LEVELS: tuple[SeniorityLevel, ...] = (
    "intern",
    "junior",
    "mid",
    "senior",
    "staff_lead",
    "unknown",
)
EMPLOYMENT_TYPES: tuple[EmploymentType, ...] = (
    "full_time",
    "part_time",
    "contract",
    "internship",
    "unknown",
)
POSTING_STATUSES: tuple[JobPostingStatus, ...] = ("new", "saved", "applied", "ignored")


@dataclass(frozen=True)
class BoardDefinition:
    """Metadata describing a supported Job Board across OmniBrief ingestion tracks."""

    id: str
    name: str
    track: Literal["jobspy", "ats", "vietnam_native"]
    region: str
    is_available: bool
    enabled_by_default: bool
    description: str


@dataclass(frozen=True)
class OnboardingRolePreset:
    """Starter target-role preset offered in 1-click Job Scout onboarding."""

    id: RoleCategory
    label: str
    keywords: tuple[str, ...]


@dataclass(frozen=True)
class StarterAtsPreset:
    """Curated AI/Tech company ATS board URL offered optionally during onboarding."""

    id: str
    company: str
    provider: Literal["greenhouse", "lever", "ashby", "workday", "workable"]
    ats_url: str


SUPPORTED_BOARDS: tuple[BoardDefinition, ...] = (
    BoardDefinition(
        id="linkedin",
        name="LinkedIn Jobs",
        track="jobspy",
        region="Vietnam & Global Remote",
        is_available=True,
        enabled_by_default=True,
        description="Global and Vietnam engineering roles via JobSpy LinkedIn queries.",
    ),
    BoardDefinition(
        id="indeed",
        name="Indeed",
        track="jobspy",
        region="Vietnam & Global Remote",
        is_available=True,
        enabled_by_default=True,
        description="Regional and international postings via JobSpy Indeed queries.",
    ),
    BoardDefinition(
        id="ats",
        name="Company ATS",
        track="ats",
        region="Direct Employer Boards",
        is_available=True,
        enabled_by_default=False,
        description="Direct Greenhouse, Lever, Ashby, and Workday company career boards.",
    ),
    BoardDefinition(
        id="topdev",
        name="TopDev",
        track="vietnam_native",
        region="Vietnam",
        is_available=True,
        enabled_by_default=True,
        description="Vietnam tech & engineering openings from TopDev public API.",
    ),
    BoardDefinition(
        id="vietnamworks",
        name="VietnamWorks",
        track="vietnam_native",
        region="Vietnam",
        is_available=True,
        enabled_by_default=True,
        description="Bilingual Vietnam engineering roles from VietnamWorks search API.",
    ),
    BoardDefinition(
        id="itviec",
        name="ITViec",
        track="vietnam_native",
        region="Vietnam",
        is_available=True,
        enabled_by_default=True,
        description="Vietnam IT openings from ITViec with optional Playwright fallback.",
    ),
)

ONBOARDING_ROLE_PRESETS: tuple[OnboardingRolePreset, ...] = (
    OnboardingRolePreset(
        id="ai_ml",
        label="AI / ML Engineer",
        keywords=("AI Engineer", "Machine Learning Engineer", "LLM Engineer"),
    ),
    OnboardingRolePreset(
        id="backend",
        label="Backend Engineer",
        keywords=("Backend Engineer", "Python Backend", "Golang Developer"),
    ),
    OnboardingRolePreset(
        id="fullstack",
        label="Fullstack Engineer",
        keywords=("Fullstack Engineer", "Full Stack Developer"),
    ),
    OnboardingRolePreset(
        id="frontend",
        label="Frontend Engineer",
        keywords=("Frontend Engineer", "React TypeScript Engineer"),
    ),
    OnboardingRolePreset(
        id="data",
        label="Data Engineer / Scientist",
        keywords=("Data Engineer", "Data Scientist"),
    ),
    OnboardingRolePreset(
        id="devops_cloud",
        label="DevOps / Cloud / SRE",
        keywords=("DevOps Engineer", "Site Reliability Engineer", "Platform Engineer"),
    ),
    OnboardingRolePreset(
        id="mobile",
        label="Mobile Engineer",
        keywords=("Mobile Engineer", "iOS Android Flutter"),
    ),
    OnboardingRolePreset(
        id="security",
        label="Security Engineer",
        keywords=("Security Engineer", "AppSec Engineer"),
    ),
    OnboardingRolePreset(
        id="product_design",
        label="Product & Design",
        keywords=("Product Manager", "Product Designer"),
    ),
)

STARTER_ATS_PRESETS: tuple[StarterAtsPreset, ...] = (
    StarterAtsPreset(
        id="anthropic",
        company="Anthropic",
        provider="greenhouse",
        ats_url="https://boards.greenhouse.io/anthropic",
    ),
    StarterAtsPreset(
        id="openai",
        company="OpenAI",
        provider="ashby",
        ats_url="https://jobs.ashbyhq.com/openai",
    ),
    StarterAtsPreset(
        id="huggingface",
        company="Hugging Face",
        provider="workable",
        ats_url="https://apply.workable.com/huggingface",
    ),
    StarterAtsPreset(
        id="cohere",
        company="Cohere",
        provider="ashby",
        ats_url="https://jobs.ashbyhq.com/cohere",
    ),
    StarterAtsPreset(
        id="scaleai",
        company="Scale AI",
        provider="greenhouse",
        ats_url="https://boards.greenhouse.io/scaleai",
    ),
    StarterAtsPreset(
        id="vercel",
        company="Vercel",
        provider="greenhouse",
        ats_url="https://boards.greenhouse.io/vercel",
    ),
)

_TRACKING_PARAM_PREFIXES = ("utm_", "trk_")
_TRACKING_PARAM_NAMES = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_src",
        "refid",
        "referer",
        "referrer",
        "source",
        "src",
        "trk",
        "trackingid",
        "from",
        "igshid",
        "si",
        "position",
        "pageNum",
        "pagenum",
        "vjk",
        "advn",
        "tk",
    }
)

_COMPANY_PREFIX_RE = re.compile(
    r"^(?:công\s+ty\s+(?:tnhh|cổ\s+phần|cp|tm|dv)|cty\s+(?:tnhh|cp)|company)\b[\s.,-]*",
    re.IGNORECASE,
)
_COMPANY_SUFFIX_RE = re.compile(
    r"(?:,?\s*(?:inc\.?|incorporated|llc|ltd\.?|limited|corp\.?|corporation|"
    r"co\.?|company|plc|gmbh|pte\.?\s*ltd\.?|jsc|tnhh|cổ\s+phần|vietnam|vn))+$",
    re.IGNORECASE,
)
_NON_ALNUM_SPACE_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")
_HORIZONTAL_WS_RE = re.compile(r"[^\S\n]+")
_LINE_TRIM_RE = re.compile(r" *\n *")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_IGNORED_HTML_TAGS = frozenset(
    {
        "script",
        "style",
        "head",
        "title",
        "noscript",
        "svg",
        "iframe",
        "object",
        "embed",
        "form",
        "template",
    }
)
_PARAGRAPH_BREAK_TAGS = frozenset(
    {"p", "div", "section", "article", "main", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote"}
)
_LINE_BREAK_TAGS = frozenset({"br", "li", "tr"})


@dataclass(frozen=True)
class NormalizedLocation:
    """Normalized city/country/dedup-bucket derived from raw board location text."""

    city: str | None
    country: str | None
    location_bucket: str


def strip_diacritics(value: str) -> str:
    """Fold Unicode accents (including Vietnamese `đ`/`Đ`) into ASCII lowercase text."""
    replaced = value.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFKD", replaced)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def canonicalize_job_url(raw_url: str) -> str:
    """Normalize an HTTP(S) job URL by removing tracking query params and fragments."""
    trimmed = raw_url.strip()
    parsed = urlparse(trimmed)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError("Job URL must use http or https scheme with a valid host.")

    hostname = parsed.hostname.lower()
    formatted_host = f"[{hostname}]" if ":" in hostname else hostname
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    netloc = f"{formatted_host}:{port}" if port is not None else formatted_host

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    filtered_params = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=False)
        if not (
            key.lower() in _TRACKING_PARAM_NAMES
            or any(key.lower().startswith(prefix) for prefix in _TRACKING_PARAM_PREFIXES)
        )
    ]
    filtered_params.sort()
    query = urlencode(filtered_params, doseq=True)
    return urlunparse((scheme, netloc, path, "", query, ""))


def compute_canonical_url_hash(canonical_url: str) -> str:
    """Return lowercase SHA-256 hex digest of a canonical job URL."""
    return hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()


def normalize_company_name(company: str) -> str:
    """Normalize company display name for cross-board deduplication."""
    cleaned = html.unescape(company).strip()
    cleaned = _COMPANY_PREFIX_RE.sub("", cleaned)
    # Strip chained corporate suffixes such as "Corp., Ltd." iteratively.
    for _ in range(3):
        updated = _COMPANY_SUFFIX_RE.sub("", cleaned).strip(" ,.-")
        if updated == cleaned:
            break
        cleaned = updated
    folded = strip_diacritics(cleaned).lower()
    alnum = _NON_ALNUM_SPACE_RE.sub(" ", folded)
    collapsed = _WHITESPACE_RE.sub(" ", alnum).strip()
    return collapsed or strip_diacritics(company).lower().strip()


def normalize_role_title(title: str) -> str:
    """Normalize a job title into canonical lowercase tokens for Stage-2 dedup."""
    folded = strip_diacritics(html.unescape(title)).lower()
    alnum = _NON_ALNUM_SPACE_RE.sub(" ", folded)
    return _WHITESPACE_RE.sub(" ", alnum).strip()


def normalize_location(
    location_raw: str | None,
    *,
    country: str | None = None,
    work_mode: WorkMode = "unknown",
) -> NormalizedLocation:
    """Normalize Vietnam & global city aliases and compute a stable dedup bucket."""
    raw = (location_raw or "").strip()
    folded = strip_diacritics(raw).lower()
    resolved_country = country.strip() if country and country.strip() else None

    city: str | None = None
    if any(
        alias in folded
        for alias in (
            "ho chi minh",
            "hcmc",
            "tp.hcm",
            "tp hcm",
            "tphcm",
            "saigon",
            "sai gon",
            "quan 1",
            "quan 7",
            "thu duc",
        )
    ) or re.search(r"\bhcm\b", folded):
        city = "Ho Chi Minh City"
        resolved_country = resolved_country or "Vietnam"
    elif any(alias in folded for alias in ("ha noi", "hanoi")):
        city = "Hanoi"
        resolved_country = resolved_country or "Vietnam"
    elif any(alias in folded for alias in ("da nang", "danang")):
        city = "Da Nang"
        resolved_country = resolved_country or "Vietnam"
    elif "binh duong" in folded:
        city = "Binh Duong"
        resolved_country = resolved_country or "Vietnam"
    elif "can tho" in folded:
        city = "Can Tho"
        resolved_country = resolved_country or "Vietnam"
    elif "vietnam" in folded or "viet nam" in folded:
        resolved_country = resolved_country or "Vietnam"
    elif raw and work_mode != "remote" and "remote" not in folded and "anywhere" not in folded:
        first_segment = raw.split(",", 1)[0].strip()
        if first_segment and len(first_segment) <= 128:
            city = first_segment

    if work_mode == "remote" and city is None:
        bucket = "remote"
    elif city is not None:
        bucket = strip_diacritics(city).lower()
    elif resolved_country is not None:
        bucket = strip_diacritics(resolved_country).lower()
    elif work_mode == "remote":
        bucket = "remote"
    else:
        bucket = "unknown"

    return NormalizedLocation(city=city, country=resolved_country, location_bucket=bucket)


def compute_dedup_fingerprint(
    *,
    company: str,
    title: str,
    city: str | None,
    work_mode: WorkMode,
) -> str:
    """Compute Stage-2 cross-board fingerprint over normalized company, title, and location."""
    company_norm = normalize_company_name(company)
    title_norm = normalize_role_title(title)
    if work_mode == "remote" and not city:
        loc_bucket = "remote"
    elif city:
        loc_bucket = strip_diacritics(city).lower()
    else:
        loc_bucket = "unknown"
    payload = f"{company_norm}|{title_norm}|{loc_bucket}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class _JobHtmlSanitizer(HTMLParser):
    """Stdlib HTMLParser stripping scripts/styles/links/comments into clean plain text."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._ignored_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        _ = attrs
        lowered = tag.lower()
        if lowered in _IGNORED_HTML_TAGS:
            self._ignored_stack.append(lowered)
            return
        if self._ignored_stack or lowered == "img":
            return
        if lowered in _PARAGRAPH_BREAK_TAGS:
            self._chunks.append("\n\n")
        elif lowered in _LINE_BREAK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if self._ignored_stack:
            if lowered in _IGNORED_HTML_TAGS:
                for idx in range(len(self._ignored_stack) - 1, -1, -1):
                    if self._ignored_stack[idx] == lowered:
                        del self._ignored_stack[idx:]
                        break
            return
        if lowered in _PARAGRAPH_BREAK_TAGS:
            self._chunks.append("\n\n")
        elif lowered in _LINE_BREAK_TAGS:
            self._chunks.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        _ = attrs
        lowered = tag.lower()
        if self._ignored_stack or lowered in _IGNORED_HTML_TAGS or lowered == "img":
            return
        if lowered == "br":
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._ignored_stack and data:
            self._chunks.append(data)

    def handle_comment(self, data: str) -> None:
        _ = data

    def text(self) -> str:
        return "".join(self._chunks)


def sanitize_job_description(raw_html_or_text: str, *, max_chars: int = 20_000) -> str:
    """Strip HTML tags, scripts, styles, comments, and href URLs to safe plain text."""
    if not raw_html_or_text:
        return ""
    extractor = _JobHtmlSanitizer()
    extractor.feed(raw_html_or_text)
    extractor.close()
    raw_plain = _CONTROL_CHARS_RE.sub("", extractor.text())
    unified = raw_plain.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    horizontal = _HORIZONTAL_WS_RE.sub(" ", unified)
    lines = [_LINE_TRIM_RE.sub("\n", line).strip() for line in horizontal.split("\n")]
    collapsed = _MULTI_NEWLINE_RE.sub("\n\n", "\n".join(lines)).strip()
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[:max_chars].rstrip()
