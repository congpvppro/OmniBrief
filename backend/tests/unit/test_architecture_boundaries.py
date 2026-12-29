"""Automated module boundary checks enforcing ARC, BE, CONF, AUTH, DB, IO, and CFG rules."""

from __future__ import annotations

import ast
import importlib.util
from collections.abc import Callable
from pathlib import Path
from typing import cast

_REPO_ROOT = Path(__file__).resolve().parents[3]
_BACKEND_APP = Path(__file__).resolve().parents[2] / "app"
_AGENT_ROOT = _REPO_ROOT / "agent"
_INFRA_MODULES = {"auth", "health"}


def _feature_modules() -> tuple[str, ...]:
    modules_dir = _BACKEND_APP / "modules"
    found = [
        path.name
        for path in sorted(modules_dir.iterdir())
        if path.is_dir()
        and path.name not in _INFRA_MODULES
        and not path.name.startswith("__")
        and any(path.glob("*.py"))
    ]
    return tuple(found)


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


def test_feature_domain_modules_remain_framework_and_sdk_free() -> None:
    """Enforce ARC-03: domain logic must not import web, ORM, HTTP, or validation SDKs."""
    forbidden_prefixes = ("fastapi", "sqlalchemy", "httpx", "pydantic")
    candidates: list[Path] = []
    for mod in _feature_modules():
        mod_dir = _BACKEND_APP / "modules" / mod
        for filename in ("domain.py", "sanitize.py", "labeling.py"):
            candidate = mod_dir / filename
            if candidate.exists():
                candidates.append(candidate)

    violations: list[str] = []
    for path in candidates:
        for imported in _imported_modules(path):
            if any(
                imported == prefix or imported.startswith(f"{prefix}.")
                for prefix in forbidden_prefixes
            ):
                violations.append(f"{path.parent.name}/{path.name}:{imported}")
    assert violations == [], f"domain files must not import frameworks/ORMs/SDKs: {violations}"


def test_feature_public_facades_do_not_leak_orm_or_repository_internals() -> None:
    """Enforce ARC-10: public facades expose DTOs/contracts, never ORM/repos/routers."""
    violations: list[str] = []
    for mod in _feature_modules():
        public_path = _BACKEND_APP / "modules" / mod / "public.py"
        if not public_path.exists():
            continue
        forbidden = {
            f"app.modules.{mod}.models",
            f"app.modules.{mod}.repository",
            "sqlalchemy",
            "fastapi",
        }
        for imported in _imported_modules(public_path):
            if any(imported == item or imported.startswith(f"{item}.") for item in forbidden):
                violations.append(f"{mod}/public.py:{imported}")
    assert violations == [], f"public.py must only depend on contracts/services: {violations}"


def test_feature_modules_only_cross_import_via_public_facade() -> None:
    """Enforce ARC-03/ARC-04 dynamically across all feature modules."""
    feature_modules = _feature_modules()
    assert {"news", "email", "jobs"}.issubset(feature_modules)
    violations: list[str] = []
    for source_module in feature_modules:
        module_files = sorted((_BACKEND_APP / "modules" / source_module).rglob("*.py"))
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


def test_feature_module_imports_are_acyclic() -> None:
    """Enforce ARC-05: cross-module dependencies must form a DAG with zero cycles."""
    feature_modules = _feature_modules()
    graph: dict[str, set[str]] = {mod: set() for mod in feature_modules}
    for source_module in feature_modules:
        for path in (_BACKEND_APP / "modules" / source_module).rglob("*.py"):
            for imported in _imported_modules(path):
                for target_module in feature_modules:
                    if target_module == source_module:
                        continue
                    prefix = f"app.modules.{target_module}"
                    if imported == prefix or imported.startswith(f"{prefix}."):
                        graph[source_module].add(target_module)

    visiting: set[str] = set()
    visited: set[str] = set()
    cycles: list[str] = []

    def dfs(node: str, trail: list[str]) -> None:
        visiting.add(node)
        for nxt in sorted(graph[node]):
            if nxt in visiting:
                cycles.append(" -> ".join([*trail, nxt]))
            elif nxt not in visited:
                dfs(nxt, [*trail, nxt])
        visiting.remove(node)
        visited.add(node)

    for mod in feature_modules:
        if mod not in visited:
            dfs(mod, [mod])
    assert cycles == [], f"Cyclic dependencies detected across feature modules: {cycles}"


def test_feature_routers_do_not_import_persistence_or_orm() -> None:
    """Enforce BE-01: HTTP routers delegate to services and never touch ORM/repos."""
    violations: list[str] = []
    for mod in _feature_modules():
        router_path = _BACKEND_APP / "modules" / mod / "router.py"
        if not router_path.exists():
            continue
        forbidden = (
            "sqlalchemy",
            f"app.modules.{mod}.models",
            f"app.modules.{mod}.repository",
        )
        for imported in _imported_modules(router_path):
            if any(imported == item or imported.startswith(f"{item}.") for item in forbidden):
                violations.append(f"{mod}/router.py:{imported}")
    assert violations == [], f"Routers must delegate to services, not ORM/repo: {violations}"


def test_feature_repositories_do_not_import_http_or_llm() -> None:
    """Enforce BE-03: repositories own persistence only, not HTTP or LLM concerns."""
    violations: list[str] = []
    for mod in _feature_modules():
        repo_path = _BACKEND_APP / "modules" / mod / "repository.py"
        if not repo_path.exists():
            continue
        forbidden = ("fastapi", "app.infrastructure.llm")
        for imported in _imported_modules(repo_path):
            if any(imported == item or imported.startswith(f"{item}.") for item in forbidden):
                violations.append(f"{mod}/repository.py:{imported}")
    assert violations == [], (
        f"Repositories must not import FastAPI or LLM clients (BE-03): {violations}"
    )


def _node_uses_verified_actor(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    nodes_to_check: list[ast.expr] = []
    for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
        if arg.annotation is not None:
            nodes_to_check.append(arg.annotation)
    nodes_to_check.extend(d for d in node.args.defaults if d is not None)
    nodes_to_check.extend(d for d in node.args.kw_defaults if d is not None)
    for root in nodes_to_check:
        for child in ast.walk(root):
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Name)
                and child.func.id == "Depends"
                and any(
                    isinstance(arg, ast.Name) and arg.id == "get_verified_actor"
                    for arg in child.args
                )
            ):
                return True
    return False


def test_feature_routers_require_verified_actor() -> None:
    """Enforce AUTH-01/SEC-01: every feature route handler injects `get_verified_actor`."""
    http_methods = {"get", "post", "put", "patch", "delete"}
    violations: list[str] = []
    for mod in _feature_modules():
        router_path = _BACKEND_APP / "modules" / mod / "router.py"
        if not router_path.exists():
            continue
        tree = ast.parse(router_path.read_text(encoding="utf-8"), filename=str(router_path))
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            is_route = any(
                isinstance(dec, ast.Call)
                and isinstance(dec.func, ast.Attribute)
                and dec.func.attr in http_methods
                for dec in node.decorator_list
            )
            if is_route and not _node_uses_verified_actor(node):
                violations.append(f"{mod}/router.py:{node.name}")
    assert violations == [], (
        f"Every feature route must depend on `get_verified_actor` (AUTH-01): {violations}"
    )


def test_orm_datetime_columns_are_timezone_aware() -> None:
    """Enforce DB-09: SQLAlchemy DateTime columns must pass `timezone=True`."""
    violations: list[str] = []
    for mod in _feature_modules():
        models_path = _BACKEND_APP / "modules" / mod / "models.py"
        if not models_path.exists():
            continue
        tree = ast.parse(models_path.read_text(encoding="utf-8"), filename=str(models_path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func_name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else (node.func.attr if isinstance(node.func, ast.Attribute) else "")
            )
            if func_name != "DateTime":
                continue
            has_tz = any(
                kw.arg == "timezone"
                and isinstance(kw.value, ast.Constant)
                and kw.value.value is True
                for kw in node.keywords
            )
            if not has_tz:
                violations.append(f"{mod}/models.py:{node.lineno}")
    assert violations == [], (
        f"ORM DateTime columns must specify timezone=True (DB-09): {violations}"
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


def test_modules_and_workers_do_not_read_os_environ_directly() -> None:
    """Enforce CONF-01: modules and workers must receive typed config, not read env vars."""
    candidates = sorted(
        list((_BACKEND_APP / "modules").rglob("*.py"))
        + list((_BACKEND_APP / "workers").rglob("*.py"))
    )
    violations: list[str] = []
    for path in candidates:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
                and node.attr in {"environ", "getenv"}
            ):
                violations.append(f"{path.relative_to(_BACKEND_APP)}:{node.lineno}")
            elif isinstance(node, ast.ImportFrom) and node.module == "os":
                for alias in node.names:
                    if alias.name in {"environ", "getenv"}:
                        violations.append(f"{path.relative_to(_BACKEND_APP)}:{node.lineno}")
    assert violations == [], (
        f"modules/workers must inject scoped settings instead of reading os env: {violations}"
    )


def test_httpx_clients_specify_explicit_timeout() -> None:
    """Enforce IO-01: every httpx Client/AsyncClient instantiation must set `timeout=`."""
    violations: list[str] = []
    for path in sorted(_BACKEND_APP.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "httpx"
                and node.func.attr in {"AsyncClient", "Client"}
                and not any(kw.arg == "timeout" for kw in node.keywords)
            ):
                violations.append(f"{path.relative_to(_BACKEND_APP)}:{node.lineno}")
    assert violations == [], (
        f"httpx client instantiations must declare explicit timeout= (IO-01): {violations}"
    )


def test_agent_package_never_imports_backend_internals() -> None:
    """Enforce ADR-0010 / ARC-04 / ARC-08: `agent/` must never import backend `app.*`."""
    assert _AGENT_ROOT.exists(), "Expected top-level `agent/` package directory."
    violations: list[str] = []
    for path in sorted(_AGENT_ROOT.rglob("*.py")):
        if "tests" in path.relative_to(_AGENT_ROOT).parts:
            continue
        for imported in _imported_modules(path):
            if imported == "app" or imported.startswith("app."):
                violations.append(f"{path.relative_to(_AGENT_ROOT)}:{imported}")
    assert violations == [], (
        f"`agent/` must communicate via contracts, never importing backend `app.*`: {violations}"
    )


def test_agent_httpx_clients_specify_explicit_timeout() -> None:
    """Enforce IO-01 across `agent/` HTTP adapters."""
    assert _AGENT_ROOT.exists(), "Expected top-level `agent/` package directory."
    violations: list[str] = []
    for path in sorted(_AGENT_ROOT.rglob("*.py")):
        if "tests" in path.relative_to(_AGENT_ROOT).parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "httpx"
                and node.func.attr in {"AsyncClient", "Client"}
                and not any(kw.arg == "timeout" for kw in node.keywords)
            ):
                violations.append(f"{path.relative_to(_AGENT_ROOT)}:{node.lineno}")
    assert violations == [], (
        f"`agent/` httpx client instantiations must declare explicit timeout=: {violations}"
    )


def test_agent_runtime_does_not_read_os_environ_directly() -> None:
    """Enforce CONF-01: only `agent/config.py`, evaluation, and tests may read env vars."""
    assert _AGENT_ROOT.exists(), "Expected top-level `agent/` package directory."
    violations: list[str] = []
    for path in sorted(_AGENT_ROOT.rglob("*.py")):
        rel_parts = path.relative_to(_AGENT_ROOT).parts
        if rel_parts == ("config.py",) or rel_parts[0] in {"tests", "evaluation"}:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "os"
                and node.attr in {"environ", "getenv"}
            ):
                violations.append(f"{path.relative_to(_AGENT_ROOT)}:{node.lineno}")
            elif isinstance(node, ast.ImportFrom) and node.module == "os":
                for alias in node.names:
                    if alias.name in {"environ", "getenv"}:
                        violations.append(f"{path.relative_to(_AGENT_ROOT)}:{node.lineno}")
    assert violations == [], (
        f"`agent/` runtime modules must inject AgentSettings, not read os env: {violations}"
    )


def test_ci_workflow_installs_and_typechecks_agent_package() -> None:
    """Ensure GitHub Actions installs `agent/` and runs mypy over both `backend` and `agent`."""
    ci_path = _REPO_ROOT / ".github" / "workflows" / "ci.yml"
    text = ci_path.read_text(encoding="utf-8")
    assert '"./agent' in text, "ci.yml must install the `agent` package for pytest/runtime imports."
    assert "mypy backend agent" in text, "ci.yml must run mypy across both `backend` and `agent`."


def test_secret_scanner_detects_phase4_api_key_prefixes() -> None:
    """Ensure `.env.example` scanner catches LangSmith (`lsv2_`) and Tavily (`tvly-`) keys."""
    script_path = _REPO_ROOT / "scripts" / "check_secrets_example.py"
    spec = importlib.util.spec_from_file_location("check_secrets_example_lines", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    scan_lines = cast(Callable[[list[str]], list[tuple[int, str]]], module.scan_env_example_lines)
    findings = scan_lines(
        [
            "LANGSMITH_API_KEY=lsv2_pt_abcdefghijklmnop",
            "TAVILY_API_KEY=tvly-abcdefghijklmnop",
        ]
    )
    rules = {rule for _, rule in findings}
    assert {"langsmith_api_key", "tavily_api_key"}.issubset(rules)
