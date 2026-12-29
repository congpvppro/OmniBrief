"""Scan .env.example for non-placeholder secret values without reading .env."""

from __future__ import annotations

import re
import sys
from pathlib import Path

_PLACEHOLDER_MARKERS = (
    "replace-with",
    "change-me",
    "your-",
    "example",
    "omnibrief_dev_password",
    "postgres:postgres@",
    "user:password@",
    "<",
)

_SECRET_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("google_oauth_client_secret", re.compile(r"GOCSPX-[A-Za-z0-9_-]{8,}")),
    ("vercel_ai_gateway_key", re.compile(r"\bvck_[A-Za-z0-9_-]{12,}")),
    ("groq_api_key", re.compile(r"\bgsk_[A-Za-z0-9_-]{12,}")),
    ("langsmith_api_key", re.compile(r"\blsv2_[A-Za-z0-9_-]{12,}")),
    ("tavily_api_key", re.compile(r"\btvly-[A-Za-z0-9_-]{12,}")),
    ("openai_or_generic_sk_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{16,}")),
    (
        "google_oauth_client_id",
        re.compile(r"\b\d{6,}-[a-z0-9]+\.apps\.googleusercontent\.com\b"),
    ),
    (
        "postgres_non_placeholder_url",
        re.compile(r"postgresql(?:\+\w+)?://[^:\s]+:[^@\s]+@[^\s]+"),
    ),
)


def scan_env_example_lines(lines: list[str]) -> list[tuple[int, str]]:
    """Return `(line_number, rule_name)` violations for non-placeholder secret values."""
    violations: list[tuple[int, str]] = []
    for idx, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lowered = stripped.lower()
        for rule_name, pattern in _SECRET_RULES:
            if pattern.search(stripped):
                if rule_name == "postgres_non_placeholder_url" and any(
                    marker in lowered for marker in _PLACEHOLDER_MARKERS
                ):
                    continue
                violations.append((idx, rule_name))
    return violations


def scan_env_example_file(path: Path) -> list[tuple[int, str]]:
    """Read `.env.example` and scan lines for accidental secret values."""
    if not path.exists():
        return []
    return scan_env_example_lines(path.read_text(encoding="utf-8").splitlines())


def main() -> int:
    repo_root = Path(__file__).resolve().parents[1]
    target = repo_root / ".env.example"
    violations = scan_env_example_file(target)
    if violations:
        for line_no, rule_name in violations:
            print(f"ERROR: {target.name}:{line_no}: matched secret rule '{rule_name}'")
        return 1
    print("OK: .env.example contains no real secret patterns.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
