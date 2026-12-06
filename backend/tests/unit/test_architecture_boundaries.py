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
