"""Source-First Hybrid Labeling, bilingual EN/VI rules, and VND/USD salary normalization."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.modules.jobs.domain import (
    EMPLOYMENT_TYPES,
    ROLE_CATEGORIES,
    SENIORITY_LEVELS,
    WORK_MODES,
    EmploymentType,
    RoleCategory,
    SalaryInterval,
    SeniorityLevel,
    WorkMode,
    normalize_location,
    sanitize_job_description,
    strip_diacritics,
)


@dataclass(frozen=True)
class ParsedSalary:
    """Normalized integer salary bounds alongside preserved raw disclosure."""

    salary_min: int | None
    salary_max: int | None
    salary_currency: str | None
    salary_interval: SalaryInterval | None
    salary_raw: str | None


@dataclass(frozen=True)
class JobClassificationResult:
    """Structured facets, clean tags, skills, and sanitized description for a Job Posting."""

    role_category: RoleCategory
    work_mode: WorkMode
    seniority: SeniorityLevel
    employment_type: EmploymentType
    city: str | None
    country: str | None
    salary: ParsedSalary
    source_tags: tuple[str, ...]
    labels: tuple[str, ...]
    skills: tuple[str, ...]
    description_clean: str


_NEGOTIABLE_HINTS = (
    "thoa thuan",
    "negotiable",
    "competitive",
    "canh tranh",
    "undisclosed",
    "attractive",
)
_VND_TRIEU_RE = re.compile(
    r"(?:(?P<prefix>toi|len den|up to|max|tu|from|tren)\s+)?"
    r"(?P<n1>\d+(?:[.,]\d+)?)"
    r"(?:\s*(?:-|–|—|to|den|~)\s*(?P<n2>\d+(?:[.,]\d+)?))?"
    r"\s*(?:trieu|tr\b|m\b)(?:\s*(?:vnd|vnđ|d))?",
    re.IGNORECASE,
)
_VND_FULL_RE = re.compile(
    r"(?:(?P<prefix>toi|len den|up to|max|tu|from|tren)\s+)?"
    r"(?P<n1>\d{1,3}(?:[.,]\d{3}){2,}|\d{7,10})"
    r"(?:\s*(?:-|–|—|to|den|~)\s*(?P<n2>\d{1,3}(?:[.,]\d{3}){2,}|\d{7,10}))?"
    r"\s*(?:vnd|vnđ|dong|đ)\b",
    re.IGNORECASE,
)
_USD_DOLLAR_RE = re.compile(
    r"(?:(?P<prefix>up to|max|toi|len den|from|tu)\s+)?"
    r"(?:\$|usd\s*)"
    r"(?P<n1>\d+(?:[.,]\d+)?)(?P<k1>k)?"
    r"(?:\s*(?:-|–|—|to|den|~)\s*(?:\$|usd\s*)?(?P<n2>\d+(?:[.,]\d+)?)(?P<k2>k)?)?"
    r"(?P<plus>\+)?",
    re.IGNORECASE,
)
_USD_SUFFIX_RE = re.compile(
    r"(?:(?P<prefix>up to|max|toi|len den|from|tu)\s+)?"
    r"(?P<n1>\d+(?:[.,]\d+)?)(?P<k1>k)?"
    r"(?:\s*(?:-|–|—|to|den|~)\s*(?P<n2>\d+(?:[.,]\d+)?)(?P<k2>k)?)?"
    r"\s*usd\b",
    re.IGNORECASE,
)
_DESC_SALARY_CUE_RE = re.compile(
    r"(?:luong|muc luong|salary|compensation|thu nhap)\s*:?\s*([^\n.;]{3,64})",
    re.IGNORECASE,
)

_ROLE_KEYWORDS: tuple[tuple[RoleCategory, tuple[str, ...]], ...] = (
    (
        "ai_ml",
        (
            "ai engineer",
            "ml engineer",
            "machine learning",
            "deep learning",
            "llm",
            "genai",
            "generative ai",
            "nlp",
            "computer vision",
            "ai research",
            "research scientist",
            "applied scientist",
            "mlops",
            "rag",
            "tri tue nhan tao",
            "hoc may",
            "ky su ai",
        ),
    ),
    (
        "security",
        (
            "security engineer",
            "appsec",
            "devsecops",
            "cybersecurity",
            "infosec",
            "penetration test",
            "pentest",
            "soc analyst",
            "an toan thong tin",
            "bao mat",
        ),
    ),
    (
        "mobile",
        (
            "mobile engineer",
            "mobile developer",
            "ios engineer",
            "ios developer",
            "android engineer",
            "android developer",
            "flutter",
            "react native",
            "swift",
            "kotlin",
            "lap trinh mobile",
        ),
    ),
    (
        "data",
        (
            "data engineer",
            "data scientist",
            "data analyst",
            "analytics engineer",
            "bi engineer",
            "etl",
            "data platform",
            "ky su du lieu",
            "phan tich du lieu",
            "khoa hoc du lieu",
        ),
    ),
    (
        "devops_cloud",
        (
            "devops",
            "site reliability",
            "sre",
            "platform engineer",
            "cloud engineer",
            "infrastructure engineer",
            "kubernetes",
            "terraform",
            "ha tang",
        ),
    ),
    (
        "fullstack",
        (
            "fullstack",
            "full-stack",
            "full stack",
        ),
    ),
    (
        "frontend",
        (
            "frontend",
            "front-end",
            "front end",
            "react developer",
            "react engineer",
            "next.js",
            "vue developer",
            "angular developer",
            "ui engineer",
        ),
    ),
    (
        "backend",
        (
            "backend",
            "back-end",
            "back end",
            "server engineer",
            "api engineer",
            "python developer",
            "python engineer",
            "golang",
            "go developer",
            "java developer",
            "rust developer",
            "node.js developer",
            "fastapi",
            "django",
            "spring boot",
        ),
    ),
    (
        "product_design",
        (
            "product manager",
            "product owner",
            "product designer",
            "ux designer",
            "ui/ux",
            "ux researcher",
        ),
    ),
)

_SKILL_PATTERNS: tuple[tuple[str, str], ...] = (
    ("Python", r"\bpython\b"),
    ("PyTorch", r"\bpytorch\b"),
    ("TensorFlow", r"\btensorflow\b"),
    ("LLM", r"\bllms?\b"),
    ("RAG", r"\brag\b"),
    ("LangChain", r"\blangchain\b"),
    ("LangGraph", r"\blanggraph\b"),
    ("FastAPI", r"\bfastapi\b"),
    ("Django", r"\bdjango\b"),
    ("PostgreSQL", r"\b(?:postgres|postgresql)\b"),
    ("pgvector", r"\bpgvector\b"),
    ("Docker", r"\bdocker\b"),
    ("Kubernetes", r"\b(?:kubernetes|k8s)\b"),
    ("AWS", r"\baws\b"),
    ("GCP", r"\bgcp\b"),
    ("Azure", r"\bazure\b"),
    ("TypeScript", r"\btypescript\b"),
    ("JavaScript", r"\bjavascript\b"),
    ("React", r"\breact(?:\.js)?\b"),
    ("Next.js", r"\bnext\.?js\b"),
    ("Node.js", r"\bnode\.?js\b"),
    ("Go", r"\b(?:golang|go)\b"),
    ("Rust", r"\brust\b"),
    ("Java", r"\bjava\b"),
    ("C++", r"\bc\+\+\b"),
    ("SQL", r"\bsql\b"),
    ("Redis", r"\bredis\b"),
    ("Kafka", r"\bkafka\b"),
    ("Spark", r"\bspark\b"),
    ("Terraform", r"\bterraform\b"),
    ("GraphQL", r"\bgraphql\b"),
    ("Flutter", r"\bflutter\b"),
    ("Swift", r"\bswift\b"),
    ("Kotlin", r"\bkotlin\b"),
)


def _parse_numeric_token(raw_num: str, *, allow_thousand_dots: bool = False) -> float:
    cleaned = raw_num.strip()
    if allow_thousand_dots and re.fullmatch(r"\d{1,3}(?:\.\d{3})+", cleaned):
        return float(cleaned.replace(".", ""))
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(",", "")
    elif re.fullmatch(r"\d{1,3}(?:,\d{3})+", cleaned):
        cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    return float(cleaned)


def _infer_interval(
    folded: str,
    *,
    currency: str,
    min_val: int | None,
    max_val: int | None,
    explicit_interval: str | None = None,
) -> SalaryInterval:
    if explicit_interval:
        norm = explicit_interval.strip().lower()
        if norm in ("yearly", "annual", "year", "yr"):
            return "yearly"
        if norm in ("monthly", "month", "mo"):
            return "monthly"
        if norm in ("weekly", "week", "wk"):
            return "weekly"
        if norm in ("hourly", "hour", "hr"):
            return "hourly"

    if any(tok in folded for tok in ("/yr", "/year", "per year", "yearly", "annual", "/nam")):
        return "yearly"
    if any(tok in folded for tok in ("/hr", "/hour", "per hour", "hourly", "/gio")):
        return "hourly"
    if any(tok in folded for tok in ("/wk", "/week", "per week", "weekly", "/tuan")):
        return "weekly"
    if any(tok in folded for tok in ("/mo", "/month", "per month", "monthly", "/thang")):
        return "monthly"

    if currency == "VND":
        return "monthly"

    ref = max_val if max_val is not None else (min_val or 0)
    if ref >= 25_000:
        return "yearly"
    if ref >= 300:
        return "monthly"
    return "hourly"


def _apply_bound_prefix(
    prefix: str | None,
    val1: int,
    val2: int | None,
) -> tuple[int | None, int | None]:
    if val2 is not None:
        low, high = min(val1, val2), max(val1, val2)
        return low, high
    pref = (prefix or "").strip().lower()
    if pref in ("toi", "len den", "up to", "max"):
        return None, val1
    return val1, None


def parse_salary(
    raw_text: str | None,
    *,
    min_amount: float | int | None = None,
    max_amount: float | int | None = None,
    currency: str | None = None,
    interval: str | None = None,
) -> ParsedSalary:
    """Parse bilingual VND/USD salary strings or structured adapter amounts."""
    raw_clean = raw_text.strip() if raw_text and raw_text.strip() else None

    if min_amount is not None or max_amount is not None:
        s_min = int(round(float(min_amount))) if min_amount is not None else None
        s_max = int(round(float(max_amount))) if max_amount is not None else None
        if s_min is not None and s_max is not None and s_min > s_max:
            s_min, s_max = s_max, s_min
        cur = currency.strip().upper() if currency and currency.strip() else "USD"
        ivl = _infer_interval(
            strip_diacritics(raw_clean or "").lower(),
            currency=cur,
            min_val=s_min,
            max_val=s_max,
            explicit_interval=interval,
        )
        return ParsedSalary(
            salary_min=s_min,
            salary_max=s_max,
            salary_currency=cur,
            salary_interval=ivl,
            salary_raw=raw_clean,
        )

    if raw_clean is None:
        return ParsedSalary(None, None, None, None, None)

    folded = strip_diacritics(raw_clean).lower()
    if any(hint in folded for hint in _NEGOTIABLE_HINTS) and not re.search(r"\d", folded):
        return ParsedSalary(None, None, None, None, raw_clean)

    # 1. VND in millions ("30 - 50 triệu", "Tới 60tr/tháng")
    if m_tr := _VND_TRIEU_RE.search(folded):
        v1 = int(round(_parse_numeric_token(m_tr.group("n1")) * 1_000_000))
        v2 = (
            int(round(_parse_numeric_token(m_tr.group("n2")) * 1_000_000))
            if m_tr.group("n2")
            else None
        )
        s_min, s_max = _apply_bound_prefix(m_tr.group("prefix"), v1, v2)
        ivl = _infer_interval(folded, currency="VND", min_val=s_min, max_val=s_max)
        return ParsedSalary(s_min, s_max, "VND", ivl, raw_clean)

    # 2. Full VND integers ("40,000,000 - 55,000,000 VND", "25.000.000 VNĐ")
    if m_vnd := _VND_FULL_RE.search(folded):
        v1 = int(round(_parse_numeric_token(m_vnd.group("n1"), allow_thousand_dots=True)))
        v2 = (
            int(round(_parse_numeric_token(m_vnd.group("n2"), allow_thousand_dots=True)))
            if m_vnd.group("n2")
            else None
        )
        s_min, s_max = _apply_bound_prefix(m_vnd.group("prefix"), v1, v2)
        ivl = _infer_interval(folded, currency="VND", min_val=s_min, max_val=s_max)
        return ParsedSalary(s_min, s_max, "VND", ivl, raw_clean)

    # 3. USD ("$2,500 - $4,000", "$140k - $180k / year", "2,000 - 3,500 USD")
    m_usd = _USD_DOLLAR_RE.search(folded) or _USD_SUFFIX_RE.search(folded)
    if m_usd is not None:
        k2 = bool(m_usd.group("k2"))
        k1 = bool(m_usd.group("k1")) or (k2 and _parse_numeric_token(m_usd.group("n1")) < 1000)
        mult1 = 1000 if k1 else 1
        mult2 = 1000 if k2 else 1
        v1 = int(round(_parse_numeric_token(m_usd.group("n1")) * mult1))
        v2 = (
            int(round(_parse_numeric_token(m_usd.group("n2")) * mult2))
            if m_usd.group("n2")
            else None
        )
        s_min, s_max = _apply_bound_prefix(m_usd.group("prefix"), v1, v2)
        ivl = _infer_interval(folded, currency="USD", min_val=s_min, max_val=s_max)
        return ParsedSalary(s_min, s_max, "USD", ivl, raw_clean)

    return ParsedSalary(None, None, None, None, raw_clean)


def _extract_salary_from_description(description_clean: str) -> ParsedSalary:
    if not description_clean:
        return ParsedSalary(None, None, None, None, None)
    folded = strip_diacritics(description_clean)
    for match in _DESC_SALARY_CUE_RE.finditer(folded):
        snippet = match.group(1).strip()
        parsed = parse_salary(snippet)
        if parsed.salary_min is not None or parsed.salary_max is not None:
            return parsed
    return ParsedSalary(None, None, None, None, None)


def clean_source_tags(raw_tags: Sequence[str | None]) -> tuple[str, ...]:
    """Trim, deduplicate case-insensitively, and preserve native source tags in order."""
    seen: set[str] = set()
    cleaned: list[str] = []
    for tag in raw_tags:
        if not tag:
            continue
        item = " ".join(tag.split()).strip()
        if not item or len(item) > 64:
            continue
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(item)
    return tuple(cleaned)


def _infer_role_category(
    *,
    native_role_category: str | None,
    title_and_tags: str,
    description_clean: str,
) -> RoleCategory:
    if native_role_category and native_role_category in ROLE_CATEGORIES:
        return native_role_category

    primary_haystack = strip_diacritics(title_and_tags).lower()
    for category, keywords in _ROLE_KEYWORDS:
        if any(kw in primary_haystack for kw in keywords):
            return category

    body_haystack = strip_diacritics(description_clean[:3000]).lower()
    for category, keywords in _ROLE_KEYWORDS:
        if any(kw in body_haystack for kw in keywords):
            return category

    return "other"


def _infer_work_mode(
    *,
    native_work_mode: str | None,
    is_remote: bool | None,
    title_location_tags: str,
    description_clean: str,
) -> WorkMode:
    if native_work_mode and native_work_mode in WORK_MODES and native_work_mode != "unknown":
        return native_work_mode
    if is_remote is True:
        return "remote"

    combined = strip_diacritics(f"{title_location_tags}\n{description_clean[:2000]}").lower()
    if any(
        kw in combined
        for kw in (
            "hybrid",
            "ban thoi gian tai van phong",
            "linh hoat tai van phong",
            "onsite/remote",
            "remote/onsite",
        )
    ):
        # If explicit WFH/remote is also highlighted in title/location, prefer remote.
        head = strip_diacritics(title_location_tags).lower()
        if any(kw in head for kw in ("remote", "wfh", "lam viec tu xa", "100% remote")):
            return "remote"
        return "hybrid"

    if any(
        kw in combined
        for kw in (
            "remote",
            "lam viec tu xa",
            "tu xa",
            "wfh",
            "work from home",
            "100% remote",
            "anywhere",
        )
    ):
        return "remote"

    if any(
        kw in combined
        for kw in ("onsite", "on-site", "tai van phong", "in-office", "in office", "van phong")
    ):
        return "onsite"

    return "unknown"


def _infer_seniority(
    *,
    native_seniority: str | None,
    title_and_tags: str,
) -> SeniorityLevel:
    if native_seniority and native_seniority in SENIORITY_LEVELS and native_seniority != "unknown":
        return native_seniority

    haystack = strip_diacritics(title_and_tags).lower()
    if re.search(r"\b(?:intern|internship|thuc tap)\b", haystack):
        return "intern"
    if re.search(
        r"\b(?:staff|principal|lead|tech lead|architect|head of|director|vp|truong nhom)\b",
        haystack,
    ):
        return "staff_lead"
    if re.search(r"\b(?:senior|sr\.?)\b", haystack):
        return "senior"
    if re.search(r"\b(?:mid|middle|intermediate)\b", haystack):
        return "mid"
    if re.search(r"\b(?:junior|jr\.?|fresher|entry|associate|moi tot nghiep)\b", haystack):
        return "junior"
    return "unknown"


def _infer_employment_type(
    *,
    native_employment_type: str | None,
    title_and_tags: str,
    description_clean: str,
) -> EmploymentType:
    if (
        native_employment_type
        and native_employment_type in EMPLOYMENT_TYPES
        and native_employment_type != "unknown"
    ):
        return native_employment_type

    haystack = strip_diacritics(f"{title_and_tags}\n{description_clean[:1200]}").lower()
    if re.search(r"\b(?:internship|intern|thuc tap)\b", haystack):
        return "internship"
    if re.search(r"\b(?:contract|contractor|freelance|b2b|hop dong|thoi vu)\b", haystack):
        return "contract"
    if re.search(r"\b(?:part-time|part time|ban thoi gian)\b", haystack):
        return "part_time"
    if re.search(r"\b(?:full-time|full time|toan thoi gian|permanent)\b", haystack):
        return "full_time"
    return "unknown"


def _extract_skills(
    *,
    source_tags: Sequence[str],
    title: str,
    description_clean: str,
) -> tuple[str, ...]:
    haystack = f"{' '.join(source_tags)}\n{title}\n{description_clean[:8000]}"
    found: list[str] = []
    seen: set[str] = set()
    for canonical_name, pattern in _SKILL_PATTERNS:
        if re.search(pattern, haystack, re.IGNORECASE):
            key = canonical_name.casefold()
            if key not in seen:
                seen.add(key)
                found.append(canonical_name)
    return tuple(found)


def _build_labels(
    *,
    role_category: RoleCategory,
    work_mode: WorkMode,
    seniority: SeniorityLevel,
    salary: ParsedSalary,
    country: str | None,
) -> tuple[str, ...]:
    labels: list[str] = []
    if role_category != "other":
        labels.append(role_category.replace("_", "-"))
    if work_mode != "unknown":
        labels.append(work_mode)
    if seniority != "unknown":
        labels.append(seniority.replace("_", "-"))
    if salary.salary_min is not None or salary.salary_max is not None:
        labels.append("salary-disclosed")
    if country and strip_diacritics(country).lower() == "vietnam":
        labels.append("vietnam")
    elif work_mode == "remote":
        labels.append("global-remote")
    return tuple(labels)


def classify_job_fields(
    *,
    title: str,
    company: str,
    location_raw: str | None,
    country: str | None,
    description_raw: str,
    source_tags: Sequence[str | None] = (),
    native_role_category: str | None = None,
    native_work_mode: str | None = None,
    native_seniority: str | None = None,
    native_employment_type: str | None = None,
    is_remote: bool | None = None,
    salary_raw: str | None = None,
    salary_min_amount: float | int | None = None,
    salary_max_amount: float | int | None = None,
    salary_currency: str | None = None,
    salary_interval: str | None = None,
) -> JobClassificationResult:
    """Apply Source-First Hybrid Labeling, HTML sanitization, and VND/USD salary parsing."""
    _ = company
    description_clean = sanitize_job_description(description_raw)
    cleaned_source_tags = clean_source_tags(source_tags)
    tags_joined = " ".join(cleaned_source_tags)

    role_category = _infer_role_category(
        native_role_category=native_role_category,
        title_and_tags=f"{title} {tags_joined}",
        description_clean=description_clean,
    )
    work_mode = _infer_work_mode(
        native_work_mode=native_work_mode,
        is_remote=is_remote,
        title_location_tags=f"{title} {location_raw or ''} {tags_joined}",
        description_clean=description_clean,
    )
    seniority = _infer_seniority(
        native_seniority=native_seniority,
        title_and_tags=f"{title} {tags_joined}",
    )
    employment_type = _infer_employment_type(
        native_employment_type=native_employment_type,
        title_and_tags=f"{title} {tags_joined}",
        description_clean=description_clean,
    )
    loc = normalize_location(location_raw, country=country, work_mode=work_mode)

    parsed_salary = parse_salary(
        salary_raw,
        min_amount=salary_min_amount,
        max_amount=salary_max_amount,
        currency=salary_currency,
        interval=salary_interval,
    )
    if (
        parsed_salary.salary_min is None
        and parsed_salary.salary_max is None
        and parsed_salary.salary_raw is None
    ):
        parsed_salary = _extract_salary_from_description(description_clean)

    skills = _extract_skills(
        source_tags=cleaned_source_tags,
        title=title,
        description_clean=description_clean,
    )
    labels = _build_labels(
        role_category=role_category,
        work_mode=work_mode,
        seniority=seniority,
        salary=parsed_salary,
        country=loc.country,
    )
    return JobClassificationResult(
        role_category=role_category,
        work_mode=work_mode,
        seniority=seniority,
        employment_type=employment_type,
        city=loc.city,
        country=loc.country,
        salary=parsed_salary,
        source_tags=cleaned_source_tags,
        labels=labels,
        skills=skills,
        description_clean=description_clean,
    )
