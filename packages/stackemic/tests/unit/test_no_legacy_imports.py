from __future__ import annotations

import ast
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
PACKAGE_ROOT = REPO_ROOT / "packages" / "stackemic"
WORKSPACE_ROOT = REPO_ROOT

ACTIVE_DOC_ROOTS = (
    WORKSPACE_ROOT / "docs" / "user",
    WORKSPACE_ROOT / "docs" / "developer",
)

SCAN_DIRS = (
    PACKAGE_ROOT / "src",
    WORKSPACE_ROOT / "packages" / "adapters" / "starlette" / "src",
    WORKSPACE_ROOT / "packages" / "adapters" / "fastapi" / "src",
    WORKSPACE_ROOT / "packages" / "adapters" / "fastmcp" / "src",
    WORKSPACE_ROOT / "packages" / "plugins",
    WORKSPACE_ROOT / "packages" / "clients" / "typescript" / "src",
    WORKSPACE_ROOT / "packages" / "apps" / "devtools" / "src",
    *ACTIVE_DOC_ROOTS,
)

LEGACY_MODULE_NAMES = {
    "instance",
    "cli",
    "telemetry",
    "testing",
    "freeze",
    "dev",
    "mixins",
}

REMOVED_CORE_MODULE_FROM_IMPORTS = {
    "headers",
    "route_path",
    "stream_events",
    "cache_paths",
    "file_urls",
    "private_file",
    "redaction",
    "distributions",
    "console",
    "config",
    "interfaces",
    "docs",
    "type_contract",
    "endpoint_schema",
    "endpoint_transport",
    "endpoint_context",
    "capabilities",
    "context_services",
    "ctx",
    "ownership",
    "tenancy",
    "runtime_project",
    "managed_commit",
    "execution_contracts",
    "pipeline",
    "observability",
    "async_utils",
    "policies",
    "error_mapping",
    "error_codes",
    "orbit",
    "registry",
}

LEGACY_IMPORT_PATTERN = re.compile(
    r"^\s*(?:from|import)\s+stackemic\.(?P<module>[a-zA-Z_][a-zA-Z0-9_]*)\b",
    re.MULTILINE,
)

ROOT_LEGACY_RELATIVE_PATTERN = re.compile(
    r"^\s*from\s+\.(?P<module>[a-zA-Z_][a-zA-Z0-9_]*)\b",
    re.MULTILINE,
)

LEGACY_TEXT_PATTERNS = (
    r"instance\.adapter_context(?![A-Za-z0-9_])",
    r"instance\.adapter(?![A-Za-z0-9_])",
    r"Stackemic\._build_app\b",
    r"build_app\(instance,\s*adapter\)",
    r"PluginContext\.adapter_name\b",
    r"custom adapter \(`adapter=\.\.\.`\)",
    r"pass adapter=<registered adapter name>",
    r"auth runtime \(`auth=\{",
    r"_StarletteRouterBuilder",
    r"router_for\(",
    r"routes_from_config",
    r"stackemic\.adapters\.base",
    r"(?<!packages/adapters/)stackemic/src/stackemic/adapters/starlette",
    r"(?<!packages/)apps/devtools",
    r"packages/stackemic-fastapi",
    r"packages/stackemic-fastmcp",
)

DEVTOOLS_SOURCE_DIRS = (
    WORKSPACE_ROOT / "packages" / "stackemic" / "src",
    WORKSPACE_ROOT / "packages" / "apps" / "devtools" / "src",
)


def _python_files() -> list[Path]:
    missing = [root for root in ACTIVE_DOC_ROOTS if not root.is_dir()]
    assert not missing, "Canonical documentation roots missing: " + ", ".join(map(str, missing))
    empty = [root for root in ACTIVE_DOC_ROOTS if not any(root.rglob("*.md"))]
    assert not empty, "Canonical documentation roots empty: " + ", ".join(map(str, empty))
    files: list[Path] = []
    for root in SCAN_DIRS:
        patterns = (
            ("*.py", "*.md")
            if root == PACKAGE_ROOT / "src" or root in ACTIVE_DOC_ROOTS
            else ("*.py",)
        )
        for pattern in patterns:
            files.extend(path for path in root.rglob(pattern) if "/__pycache__/" not in str(path))
    return files


def _has_legacy_text(content: str, token: str) -> bool:
    """Ignore explicit removal warnings while retaining stale-contract checks."""
    for match in re.finditer(token, content):
        line_start = content.rfind("\n", 0, match.start()) + 1
        line_end = content.find("\n", match.end())
        line = content[line_start:] if line_end < 0 else content[line_start:line_end]
        lowered = line.lower()
        if token == r"router_for\(" and "do not use removed" in lowered:
            continue
        if token == r"stackemic\.adapters\.base" and "do not add compatibility aliases" in lowered:
            continue
        return True
    return False


def test_legacy_text_matcher_only_exempts_explicit_removal_warnings() -> None:
    cases = (
        ("Do not use removed `router_for(...)` application wiring.", r"router_for\(", False),
        ("Use `router_for(...)` application wiring.", r"router_for\(", True),
        (
            "Do not add compatibility aliases for `stackemic.adapters.base`.",
            r"stackemic\.adapters\.base",
            False,
        ),
        (
            "Compatibility aliases for `stackemic.adapters.base` remain supported.",
            r"stackemic\.adapters\.base",
            True,
        ),
    )
    for content, token, expected in cases:
        assert _has_legacy_text(content, token) is expected


def _active_workspace_python_files() -> list[Path]:
    roots = (
        WORKSPACE_ROOT / "packages",
        WORKSPACE_ROOT / "tools",
        WORKSPACE_ROOT / "examples",
        WORKSPACE_ROOT / "scripts",
    )
    return sorted(
        path
        for root in roots
        if root.exists()
        for path in root.rglob("*.py")
        if "__pycache__" not in path.parts
    )


def test_no_deprecated_asyncio_coroutine_introspection() -> None:
    offenders: list[str] = []

    for path in (PACKAGE_ROOT / "src").rglob("*.py"):
        if "asyncio.iscoroutinefunction" in path.read_text(encoding="utf-8"):
            offenders.append(str(path.relative_to(REPO_ROOT)))

    assert not offenders, (
        "Deprecated asyncio.iscoroutinefunction calls found; use "
        "inspect.iscoroutinefunction instead:\n" + "\n".join(sorted(offenders))
    )


def test_no_legacy_absolute_imports() -> None:
    offenders: list[str] = []

    for path in _python_files():
        content = path.read_text(encoding="utf-8")
        for match in LEGACY_IMPORT_PATTERN.finditer(content):
            module = match.group("module")
            if module in LEGACY_MODULE_NAMES:
                offenders.append(f"{path}:{module}")

    assert not offenders, "Legacy absolute imports found:\n" + "\n".join(sorted(offenders))


def test_no_removed_core_module_from_imports() -> None:
    offenders: list[str] = []

    for path in _active_workspace_python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or node.level != 0:
                continue
            if node.module != "stackemic.core":
                continue
            for alias in node.names:
                if alias.name in REMOVED_CORE_MODULE_FROM_IMPORTS:
                    offenders.append(
                        f"{path.relative_to(WORKSPACE_ROOT)}:{node.lineno}:{alias.name}"
                    )

    assert not offenders, (
        "Removed core module imported through `from stackemic.core import ...`:\n"
        + "\n".join(sorted(offenders))
    )


def test_no_legacy_relative_imports_from_stackemic_root_files() -> None:
    src_root = PACKAGE_ROOT / "src" / "stackemic"
    offenders: list[str] = []

    for path in src_root.glob("*.py"):
        content = path.read_text(encoding="utf-8")
        for match in ROOT_LEGACY_RELATIVE_PATTERN.finditer(content):
            module = match.group("module")
            if module in LEGACY_MODULE_NAMES:
                offenders.append(f"{path}:{module}")

    assert not offenders, "Legacy relative imports found:\n" + "\n".join(sorted(offenders))


def test_no_legacy_adapter_text_tokens_outside_plans() -> None:
    offenders: list[str] = []

    for path in _python_files():
        if "/docs/plans/" in str(path):
            continue
        content = path.read_text(encoding="utf-8")
        for token in LEGACY_TEXT_PATTERNS:
            if _has_legacy_text(content, token):
                offenders.append(f"{path}:{token}")

    assert not offenders, "Legacy adapter text found:\n" + "\n".join(sorted(offenders))


def test_no_stackemic_constructor_blocks_use_adapter_keyword() -> None:
    constructor_pattern = re.compile(r"Stackemic\s*\((?P<body>[\s\S]{0,1200}?)\)", re.MULTILINE)
    scan_roots = [
        WORKSPACE_ROOT / "examples",
        *ACTIVE_DOC_ROOTS,
        WORKSPACE_ROOT / "packages" / "adapters",
        WORKSPACE_ROOT / "packages" / "plugins",
    ]
    scan_files = [
        WORKSPACE_ROOT / "README.md",
        WORKSPACE_ROOT / "ARCHITECTURE.md",
    ]

    for root in scan_roots:
        if root.exists():
            scan_files.extend(
                path for path in root.rglob("*") if path.is_file() and path.suffix in {".py", ".md"}
            )

    offenders: list[str] = []
    for path in scan_files:
        if not path.exists():
            continue
        path_text = path.as_posix()
        if "/docs/plans/" in path_text or "/docs/archive/" in path_text:
            continue
        content = path.read_text(encoding="utf-8")
        for match in constructor_pattern.finditer(content):
            if not re.search(r"(?<!\w)adapter\s*=", match.group("body")):
                continue
            line = content[: match.start()].count("\n") + 1
            offenders.append(f"{path}:{line}")

    assert not offenders, (
        "Legacy Stackemic(..., adapter=...) constructor blocks found:\n"
        + "\n".join(sorted(offenders))
    )


def _has_legacy_stack_plugin_ids(content: str) -> bool:
    return re.search(r"\bplugin_ids\b", content) is not None


def test_legacy_stack_plugin_ids_matcher_covers_field_access_forms() -> None:
    legacy_forms = (
        "plugin_ids?: string[]",
        '"plugin_ids": []',
        "topology_stack.get('plugin_ids', [])",
        'topology_stack["plugin_ids"]',
    )
    assert all(_has_legacy_stack_plugin_ids(form) for form in legacy_forms)
    assert not _has_legacy_stack_plugin_ids("plugin_application_ids: string[]")


def test_no_legacy_devtools_topology_tokens() -> None:
    offenders: list[str] = []

    for root in DEVTOOLS_SOURCE_DIRS:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix not in {".py", ".ts", ".tsx", ".md"}:
                continue
            if "/tests/" in path.as_posix():
                continue
            text = path.read_text(encoding="utf-8")
            if "DevtoolsViewV3" in text:
                offenders.append(f"{path}:DevtoolsViewV3")
            for line in text.splitlines():
                if "compile_devtools_view(" not in line:
                    continue
                call = line[line.index("compile_devtools_view(") :]
                if re.match(r"compile_devtools_view\(\s*[^,\n)]+\s*\)", call):
                    offenders.append(f"{path}:compile_devtools_view(one-arg)")

    frontend_types = WORKSPACE_ROOT / "packages" / "apps" / "devtools" / "src" / "devtoolsView.ts"
    frontend = frontend_types.read_text(encoding="utf-8")
    stack_type = re.search(r"(?ms)^export interface DevtoolsStack\s*\{(?P<body>.*?)^\}", frontend)
    if stack_type is None or _has_legacy_stack_plugin_ids(stack_type["body"]):
        offenders.append(f"{frontend_types}:DevtoolsStack.plugin_ids")

    topology_builder = (
        WORKSPACE_ROOT
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "runtime"
        / "devtools"
        / "topology"
        / "builder.py"
    )
    builder = topology_builder.read_text(encoding="utf-8")
    stack_records = re.search(
        r"(?ms)^        stack_records\[stack_id\] = \{(?P<body>.*?)^        \}",
        builder,
    )
    if stack_records is None or _has_legacy_stack_plugin_ids(stack_records["body"]):
        offenders.append(f"{topology_builder}:stack_records.plugin_ids")

    stack_normalizer = (
        WORKSPACE_ROOT
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "runtime"
        / "devtools"
        / "devtools_view_normalization.py"
    )
    normalizer = stack_normalizer.read_text(encoding="utf-8")
    stack_projection = re.search(r"(?ms)^def _normalize_stack_record\(.*?(?=^def |\Z)", normalizer)
    if stack_projection is None or _has_legacy_stack_plugin_ids(stack_projection[0]):
        offenders.append(f"{stack_normalizer}:_normalize_stack_record.plugin_ids")

    assert not offenders, "Legacy DevTools topology tokens found:\n" + "\n".join(sorted(offenders))


def test_typescript_strict_v3_fixtures_do_not_carry_inferred_mode_health() -> None:
    tests_root = WORKSPACE_ROOT / "packages" / "clients" / "typescript" / "tests"
    forbidden = (
        re.compile(r"^\s*active:\s*true,\s*$", re.MULTILINE),
        re.compile(r"^\s*inactive_error_code:\s*null,\s*$", re.MULTILINE),
        re.compile(r"^\s*inactive_reason_codes:\s*\[\],\s*$", re.MULTILINE),
    )
    offenders: list[str] = []

    for path in tests_root.rglob("*"):
        if not path.is_file() or path.suffix not in {".ts", ".tsx"}:
            continue
        text = path.read_text(encoding="utf-8")
        for pattern in forbidden:
            if pattern.search(text):
                offenders.append(str(path.relative_to(WORKSPACE_ROOT)))
                break

    assert not offenders, (
        "Strict V3 client fixtures still carry removed inferred-mode health fields:\n"
        + "\n".join(sorted(offenders))
    )


def test_devtools_python_fixture_does_not_carry_inferred_mode_state() -> None:
    path = (
        WORKSPACE_ROOT
        / "packages"
        / "stackemic"
        / "tests"
        / "integration"
        / "test_devtools_view_endpoint.py"
    )
    text = path.read_text(encoding="utf-8")
    forbidden = (
        r'^\s*"active":\s*True,\s*$',
        r'^\s*"inactive_error_code":\s*None,\s*$',
        r'^\s*"inactive_reason_codes":\s*\[\],\s*$',
        r'^\s*"inactive_reason_details":\s*\[\],\s*$',
        r'^\s*"invocation_variants":\s*\[\s*$',
        r'^\s*"method_state":\s*\{\s*$',
        r'^\s*"validation":\s*\{"status":',
        r'\["inactive_error_code"\]\s*=',
        r'\["inactive_reason_codes"\]\s*=',
        r'\["inactive_reason_details"\]\s*=',
        r'\["active"\]\s*=\s*False',
    )
    offenders = [pattern for pattern in forbidden if re.search(pattern, text, re.MULTILINE)]

    assert not offenders, (
        "DevTools strict-V3 fixture still carries inferred-mode state patterns:\n"
        + "\n".join(offenders)
    )


def test_webmcp_projection_does_not_read_removed_endpoint_health() -> None:
    path = WORKSPACE_ROOT / "packages" / "adapters" / "webmcp" / "src" / "projection.py"
    text = path.read_text(encoding="utf-8")

    assert 'endpoint.get("active"' not in text
    assert 'getattr(route, "active"' not in text


def test_no_legacy_fastmcp_singleton_contract() -> None:
    fastmcp_root = WORKSPACE_ROOT / "packages" / "adapters" / "fastmcp" / "src"
    paths = tuple(fastmcp_root.rglob("*.py"))
    forbidden_tokens = (
        "singleton_mcp",
        "LOCAL_SERVICE_HOME",
        "LOCAL_SERVICE_URL",
        "LOCAL_SERVICE_PORT",
        ".local_singleton_service",
    )
    forbidden_import_fragments = (
        "import fastapi",
        "from fastapi",
        "import starlette",
        "from starlette",
        "import uvicorn",
        "from uvicorn",
    )
    offenders: list[str] = []

    for path in paths:
        text = path.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            if token in text:
                offenders.append(f"{path}:{token}")
        for token in forbidden_import_fragments:
            if token in text:
                offenders.append(f"{path}:{token}")

    docs = (
        WORKSPACE_ROOT / "packages" / "adapters" / "fastmcp" / "README.md",
        WORKSPACE_ROOT / "docs" / "user" / "10-reference" / "14-adapter-outputs.md",
    )
    for path in docs:
        text = path.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            if token in text:
                offenders.append(f"{path}:{token}")

    assert not offenders, "Forbidden FastMCP singleton legacy contract tokens found:\n" + "\n".join(
        sorted(offenders)
    )


def test_no_legacy_concrete_plugin_import_tokens() -> None:
    legacy_concrete_plugin_names = [
        "TimestampsPlugin",
        "SoftDeletePlugin",
        "CachePlugin",
        "AuthPlugin",
        "RateLimitPlugin",
        "SchedulerPlugin",
        "MiddlewarePlugin",
        "LoggingPlugin",
        "BackgroundPlugin",
        "EventsPlugin",
        "AuditRuntimePlugin",
    ]
    forbidden = [
        "from stackemic.plugins import TimestampsPlugin",
        "from stackemic.plugins import SoftDeletePlugin",
        "from stackemic.plugins import CachePlugin",
        "from stackemic.plugins import AuthPlugin",
        "from stackemic.plugins import RateLimitPlugin",
        "from stackemic.plugins import SchedulerPlugin",
        "from stackemic.plugins import MiddlewarePlugin",
        "from stackemic.plugins import LoggingPlugin",
        "from stackemic.plugins import BackgroundPlugin",
        "from stackemic.plugins import EventsPlugin",
        "from stackemic.plugins import AuditRuntimePlugin",
    ]

    scan_roots = [
        REPO_ROOT / "packages" / "stackemic" / "src",
        REPO_ROOT / "packages" / "adapters",
        REPO_ROOT / "packages" / "plugins",
        *ACTIVE_DOC_ROOTS,
    ]

    offenders: list[str] = []
    for scan_root in scan_roots:
        if not scan_root.exists():
            continue
        for path in scan_root.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix not in {".py", ".md"}:
                continue
            if "/build/" in path.as_posix():
                continue
            text = path.read_text(encoding="utf-8")
            for token in forbidden:
                if token in text:
                    offenders.append(f"{path}:{token}")
            for token in legacy_concrete_plugin_names:
                if token in text:
                    offenders.append(f"{path}:{token}")

            for line in text.splitlines():
                candidate = line.strip()
                if not candidate.startswith("from stackemic.plugins."):
                    continue
                if candidate.startswith("from stackemic.plugins import"):
                    offenders.append(f"{path}:{candidate}")
                    continue
                if candidate.startswith("from stackemic.plugins.sdk") or candidate.startswith(
                    "from stackemic.plugins.manager"
                ):
                    continue
                if candidate.startswith("from stackemic.plugins import"):
                    offenders.append(f"{path}:{candidate}")

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for token in forbidden:
        if token in readme:
            offenders.append(f"README.md:{token}")
    for token in legacy_concrete_plugin_names:
        if token in readme:
            offenders.append(f"README.md:{token}")

    assert not offenders, "Legacy concrete plugin import tokens found:\n" + "\n".join(
        sorted(offenders)
    )
