"""Pure domain models and normalization helpers for `Master CV` & `Tailored CV` (`ARC-03`)."""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

SourceFormat = Literal["markdown", "text", "pdf"]
DiffChangeType = Literal["reworded", "reordered", "emphasized", "condensed", "added_confirmed"]
GroundedSource = Literal["master_cv", "owner_confirmed"]

MAX_CV_CHARS = 120_000
MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 30

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass(frozen=True)
class MasterCvRecord:
    """Authoritative single Master CV persisted for an Owner."""

    id: UUID
    owner_id: UUID
    title: str
    content_markdown: str
    source_format: SourceFormat
    source_filename: str | None
    content_hash: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class TailoredCvDiffItem:
    """Grounded diff explanation mapping a Tailored CV edit to Master CV or confirmed facts."""

    section: str
    change_type: DiffChangeType
    before: str
    after: str
    rationale: str
    grounded_in: GroundedSource = "master_cv"


@dataclass(frozen=True)
class TailoredCvRecord:
    """Job-specific Tailored CV snapshot referencing the Master CV hash."""

    id: UUID
    owner_id: UUID
    job_posting_id: UUID
    master_cv_id: UUID
    master_cv_hash: str
    job_title: str
    company: str
    tailored_markdown: str
    diffs: tuple[TailoredCvDiffItem, ...] = ()
    match_summary: dict[str, object] = field(default_factory=dict)
    confirmed_facts: tuple[str, ...] = ()
    created_at: datetime | None = None
    updated_at: datetime | None = None


def normalize_cv_markdown(raw: str) -> str:
    """Sanitize and normalize CV Markdown/plain text, rejecting empty or oversized inputs."""
    cleaned = raw.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in cleaned.split("\n")]
    normalized = "\n".join(lines).strip()
    if not normalized:
        raise ValueError("Master CV content must not be empty.")
    if len(normalized) > MAX_CV_CHARS:
        raise ValueError(f"Master CV content exceeds maximum length of {MAX_CV_CHARS} characters.")
    return normalized


def compute_cv_content_hash(content_markdown: str) -> str:
    """Compute a deterministic SHA-256 content hash for a normalized Master CV."""
    return hashlib.sha256(content_markdown.encode("utf-8")).hexdigest()


def sanitize_filename(filename: str | None) -> str | None:
    """Sanitize uploaded filename to a safe basename without control characters."""
    if not filename:
        return None
    base = os.path.basename(filename.replace("\\", "/")).strip()
    cleaned = _CONTROL_CHARS_RE.sub("", base).strip()
    if not cleaned:
        return None
    return cleaned[:255]
