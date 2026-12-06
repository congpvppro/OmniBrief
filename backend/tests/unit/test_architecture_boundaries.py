"""Automated module boundary checks enforcing ARC-03, ARC-04, and ARC-11."""

from __future__ import annotations

import ast
from pathlib import Path

_BACKEND_APP = Path(__file__).resolve().parents[2] / "app"


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    return imported


def test_news_domain_remains_framework_and_sdk_free() -> None:
    imports = _imported_modules(_BACKEND_APP / "modules" / "news" / "domain.py")
    forbidden_prefixes = ("fastapi", "sqlalchemy", "httpx", "pydantic")
    violations = [
        mod
        for mod in imports
        if any(mod == prefix or mod.startswith(f"{prefix}.") for prefix in forbidden_prefixes)
    ]
    assert violations == [], f"domain.py must not import frameworks/ORMs/SDKs: {violations}"


def test_news_public_facade_does_not_leak_orm_or_repository_internals() -> None:
    imports = _imported_modules(_BACKEND_APP / "modules" / "news" / "public.py")
    forbidden = {
        "app.modules.news.models",
        "app.modules.news.repository",
        "sqlalchemy",
        "fastapi",
    }
    violations = [
        mod
        for mod in imports
        if any(mod == item or mod.startswith(f"{item}.") for item in forbidden)
    ]
    assert violations == [], f"public.py must only depend on contracts/services: {violations}"


def test_email_domain_remains_framework_and_sdk_free() -> None:
    imports = _imported_modules(_BACKEND_APP / "modules" / "email" / "domain.py")
    forbidden_prefixes = ("fastapi", "sqlalchemy", "httpx", "pydantic")
    violations = [
        mod
        for mod in imports
        if any(mod == prefix or mod.startswith(f"{prefix}.") for prefix in forbidden_prefixes)
    ]
    assert violations == [], f"email/domain.py must not import frameworks/ORMs/SDKs: {violations}"


def test_email_sanitize_remains_framework_and_sdk_free() -> None:
    imports = _imported_modules(_BACKEND_APP / "modules" / "email" / "sanitize.py")
    forbidden_prefixes = ("fastapi", "sqlalchemy", "httpx", "pydantic")
    violations = [
        mod
        for mod in imports
        if any(mod == prefix or mod.startswith(f"{prefix}.") for prefix in forbidden_prefixes)
    ]
    assert violations == [], f"email/sanitize.py must not import frameworks/ORMs/SDKs: {violations}"


def test_email_public_facade_does_not_leak_orm_or_repository_internals() -> None:
    imports = _imported_modules(_BACKEND_APP / "modules" / "email" / "public.py")
    forbidden = {
        "app.modules.email.models",
        "app.modules.email.repository",
        "sqlalchemy",
        "fastapi",
    }
    violations = [
        mod
        for mod in imports
        if any(mod == item or mod.startswith(f"{item}.") for item in forbidden)
    ]
    assert violations == [], f"email/public.py must only depend on contracts/services: {violations}"


def test_email_and_news_do_not_import_each_others_internals() -> None:
    email_files = sorted((_BACKEND_APP / "modules" / "email").rglob("*.py"))
    news_files = sorted((_BACKEND_APP / "modules" / "news").rglob("*.py"))

    email_violations: list[str] = []
    for path in email_files:
        for mod in _imported_modules(path):
            if (
                mod == "app.modules.news" or mod.startswith("app.modules.news.")
            ) and mod != "app.modules.news.public":
                email_violations.append(f"{path.name}:{mod}")

    news_violations: list[str] = []
    for path in news_files:
        for mod in _imported_modules(path):
            if (
                mod == "app.modules.email" or mod.startswith("app.modules.email.")
            ) and mod != "app.modules.email.public":
                news_violations.append(f"{path.name}:{mod}")

    assert email_violations == [], (
        f"email module must not import news internals: {email_violations}"
    )
    assert news_violations == [], f"news module must not import email internals: {news_violations}"


def test_workers_do_not_import_orm_models_or_repositories() -> None:
    worker_files = sorted((_BACKEND_APP / "workers").rglob("*.py"))
    violations: list[str] = []
    for path in worker_files:
        for mod in _imported_modules(path):
            if (
                mod == "sqlalchemy"
                or mod.startswith("sqlalchemy.")
                or mod.endswith(".models")
                or mod.endswith(".repository")
            ):
                violations.append(f"{path.name}:{mod}")
    assert violations == [], f"workers must delegate via services, not ORM/repo: {violations}"
