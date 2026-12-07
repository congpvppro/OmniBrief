"""Automated module boundary checks enforcing ARC-03, ARC-04, ARC-11, CONF-01, IO-02, CFG-02."""

from __future__ import annotations

import ast
import importlib.util
from collections.abc import Callable
from pathlib import Path
from typing import cast

_REPO_ROOT = Path(__file__).resolve().parents[3]
_BACKEND_APP = Path(__file__).resolve().parents[2] / "app"


def _load_env_example_scanner() -> Callable[[Path], list[tuple[int, str]]]:
    script_path = _REPO_ROOT / "scripts" / "check_secrets_example.py"
    spec = importlib.util.spec_from_file_location("check_secrets_example", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return cast(Callable[[Path], list[tuple[int, str]]], module.scan_env_example_file)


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


def test_jobs_domain_and_labeling_remain_framework_and_sdk_free() -> None:
    forbidden_prefixes = ("fastapi", "sqlalchemy", "httpx", "pydantic")
    for filename in ("domain.py", "labeling.py"):
        imports = _imported_modules(_BACKEND_APP / "modules" / "jobs" / filename)
        violations = [
            mod
            for mod in imports
            if any(mod == prefix or mod.startswith(f"{prefix}.") for prefix in forbidden_prefixes)
        ]
        assert violations == [], (
            f"jobs/{filename} must not import frameworks/ORMs/SDKs: {violations}"
        )


def test_jobs_public_facade_does_not_leak_orm_or_repository_internals() -> None:
    imports = _imported_modules(_BACKEND_APP / "modules" / "jobs" / "public.py")
    forbidden = {
        "app.modules.jobs.models",
        "app.modules.jobs.repository",
        "sqlalchemy",
        "fastapi",
    }
    violations = [
        mod
        for mod in imports
        if any(mod == item or mod.startswith(f"{item}.") for item in forbidden)
    ]
    assert violations == [], f"jobs/public.py must only depend on contracts/services: {violations}"


def test_feature_modules_only_cross_import_via_public_facade() -> None:
    """Enforce ARC-03/ARC-04 symmetrically across news, email, and jobs."""
    feature_modules = ("news", "email", "jobs")
    violations: list[str] = []
    for source_module in feature_modules:
        module_files = sorted((_BACKEND_APP / "modules" / source_module).rglob("*.py"))
        assert module_files, f"Expected files in module {source_module}"
        for target_module in feature_modules:
            if target_module == source_module:
                continue
            target_prefix = f"app.modules.{target_module}"
            allowed_public = f"{target_prefix}.public"
            for path in module_files:
                for mod in _imported_modules(path):
                    if (
                        mod == target_prefix or mod.startswith(f"{target_prefix}.")
                    ) and mod != allowed_public:
                        violations.append(f"{source_module}/{path.name}:{mod}")
    assert violations == [], (
        f"Feature modules may only import sibling modules via `.public`: {violations}"
    )


def test_workers_do_not_import_orm_models_or_repositories() -> None:
    worker_files = sorted((_BACKEND_APP / "workers").rglob("*.py"))
    assert (_BACKEND_APP / "workers" / "jobs_scheduler.py") in worker_files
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


def _is_raw_asyncio_sleep_call(node: ast.Call) -> bool:
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "sleep"
        and isinstance(func.value, ast.Name)
        and func.value.id == "asyncio"
    )


def test_email_and_new_services_do_not_import_global_settings() -> None:
    """Enforce CONF-01: module services inject scoped settings rather than global `Settings`."""
    violations: list[str] = []
    for path in sorted((_BACKEND_APP / "modules").glob("*/service.py")):
        if path.parent.name == "news":
            # Phase 1 legacy service carries technical debt prior to Phase 2 boundary hardening.
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "app.core.config":
                for alias in node.names:
                    if alias.name == "Settings":
                        violations.append(f"{path.parent.name}/service.py")
    assert violations == [], f"services must inject scoped settings (CONF-01): {violations}"


def test_http_clients_do_not_call_raw_asyncio_sleep() -> None:
    """Enforce IO-02: HTTP adapters/classifiers must not hardcode raw `asyncio.sleep(...)`."""
    jobs_adapters = list((_BACKEND_APP / "modules" / "jobs" / "adapters").glob("*.py"))
    assert len(jobs_adapters) >= 6
    candidates = (
        list((_BACKEND_APP / "modules").glob("*/*client*.py"))
        + list((_BACKEND_APP / "modules").glob("*/classifier.py"))
        + list((_BACKEND_APP / "modules").glob("*/*oauth*.py"))
        + list((_BACKEND_APP / "modules").glob("*/adapters/*.py"))
        + jobs_adapters
    )
    violations: list[str] = []
    for path in sorted(set(candidates)):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _is_raw_asyncio_sleep_call(node):
                violations.append(f"{path.parent.name}/{path.name}:{node.lineno}")
    assert violations == [], (
        f"HTTP clients must use jittered backoff helpers instead of raw asyncio.sleep: {violations}"
    )


def test_env_example_contains_no_real_secrets() -> None:
    """Enforce CFG-02: `.env.example` must contain only placeholders, never live secrets."""
    scan_env_example_file = _load_env_example_scanner()
    violations = scan_env_example_file(_REPO_ROOT / ".env.example")
    assert violations == [], f".env.example contains non-placeholder secrets: {violations}"


def _has_list_annotation(annotation: ast.expr) -> bool:
    for node in ast.walk(annotation):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
            if node.value.id == "list":
                return True
    return False


def _field_has_max_bound(value: ast.expr | None) -> bool:
    if not isinstance(value, ast.Call):
        return False
    return any(kw.arg in {"max_length", "max_items"} for kw in value.keywords)


def test_request_schemas_bound_list_fields() -> None:
    """Enforce API-01/API-05: request Pydantic list fields must declare `max_length`."""
    violations: list[str] = []
    for path in sorted((_BACKEND_APP / "modules").glob("*/schemas.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef) or not node.name.endswith("Request"):
                continue
            is_pydantic = any(
                (isinstance(base, ast.Name) and base.id == "BaseModel")
                or (isinstance(base, ast.Attribute) and base.attr == "BaseModel")
                for base in node.bases
            )
            if not is_pydantic:
                continue
            for stmt in node.body:
                if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                    continue
                if _has_list_annotation(stmt.annotation) and not _field_has_max_bound(stmt.value):
                    violations.append(f"{path.parent.name}/schemas.py:{node.name}.{stmt.target.id}")
    assert violations == [], (
        f"Request schema list fields must declare max_length (API-01/API-05): {violations}"
    )


def _is_raw_str_call(node: ast.expr) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "str"


def test_services_and_routers_do_not_expose_raw_exception_strings() -> None:
    """Enforce API-08: disallow assigning `str(exc)` directly to public error fields."""
    violations: list[str] = []
    candidates = sorted(
        list((_BACKEND_APP / "modules").glob("*/service.py"))
        + list((_BACKEND_APP / "modules").glob("*/router.py"))
    )
    for path in candidates:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            for kw in node.keywords:
                if kw.arg in {"error_summary", "detail"} and _is_raw_str_call(kw.value):
                    violations.append(
                        f"{path.parent.name}/{path.name}:{node.lineno} ({kw.arg}=str(...))"
                    )
    assert violations == [], (
        f"Services/routers must sanitize internal exceptions before exposing them: {violations}"
    )
