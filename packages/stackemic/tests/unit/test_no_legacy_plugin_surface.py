from __future__ import annotations

import importlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest


@dataclass
class PluginModule:
    module: str
    export: str


ALLOWED_PLUGIN_MODULES: tuple[PluginModule, ...] = (
    PluginModule("stackemic.plugins.auth", "Auth"),
    PluginModule("stackemic.plugins.telemetry", "Telemetry"),
)

STACKEMIC_PLUGIN_EXPORTS = [
    "Auth",
    "Telemetry",
]

ACTIVE_DOC_ROOTS = (
    Path(__file__).resolve().parents[4] / "docs" / "user",
    Path(__file__).resolve().parents[4] / "docs" / "developer",
)


def _active_doc_roots() -> tuple[Path, ...]:
    missing = [root for root in ACTIVE_DOC_ROOTS if not root.is_dir()]
    assert not missing, "Canonical documentation roots missing: " + ", ".join(map(str, missing))
    empty = [root for root in ACTIVE_DOC_ROOTS if not any(root.rglob("*.md"))]
    assert not empty, "Canonical documentation roots empty: " + ", ".join(map(str, empty))
    return ACTIVE_DOC_ROOTS


FORBIDDEN_IMPORT_STRINGS = (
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
    "PluginContext.adapter_name",
)


def test_legacy_plugin_symbols_not_exported() -> None:
    import stackemic.plugins as plugins

    assert not hasattr(plugins, "StackemicPlugin")
    assert not hasattr(plugins, "BatchRuntimePlugin")
    assert not hasattr(plugins, "ModelPlugin")
    assert not hasattr(plugins, "StackemicAppProtocol")
    assert not hasattr(plugins, "MiddlewarePlugin")


def test_canonical_documentation_roots_are_nonempty() -> None:
    roots = _active_doc_roots()
    assert all(any(root.rglob("*.md")) for root in roots)


def test_plugins_base_module_removed() -> None:
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.plugins.base")


def test_concrete_plugin_modules_are_nested() -> None:
    for plugin in ALLOWED_PLUGIN_MODULES:
        module = importlib.import_module(plugin.module)
        assert hasattr(module, plugin.export), f"{plugin.module} does not export {plugin.export}"


def test_top_level_plugin_class_exports_raise() -> None:
    for plugin_name in STACKEMIC_PLUGIN_EXPORTS:
        plugin_package = importlib.import_module("stackemic.plugins")
        assert not hasattr(plugin_package, plugin_name), plugin_name


def test_plugin_namespace_import_does_not_pull_concrete_modules() -> None:
    before = {name for name in sys.modules if name.startswith("stackemic.plugins.")}
    plugins = importlib.import_module("stackemic.plugins")
    after = {name for name in sys.modules if name.startswith("stackemic.plugins.")}
    new_modules = after - before

    concrete_modules = {
        "stackemic.plugins.auth",
        "stackemic.plugins.caching",
        "stackemic.plugins.telemetry",
    }

    allowed_core_modules = {
        "stackemic.plugins",
        "stackemic.plugins.sdk",
        "stackemic.plugins.manager",
    }

    for name in new_modules:
        assert name in allowed_core_modules, f"imported unexpected plugin module {name}"
        assert name not in concrete_modules, f"imported concrete plugin module {name}"
        assert not any(name.startswith(f"{prefix}.") for prefix in concrete_modules), (
            f"imported concrete plugin module {name}"
        )

    # import only loads SDK and manager, not package-owned plugin implementations
    assert hasattr(plugins, "Plugin")
    assert hasattr(plugins, "PluginManager")


def test_no_source_file_imports_stackemic_plugins_base() -> None:
    root = Path(__file__).resolve().parents[4]
    src_root = root / "packages" / "stackemic" / "src"
    for path in src_root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "stackemic.plugins.base" not in text, str(path)


def test_legacy_plugin_class_declarations_removed() -> None:
    root = Path(__file__).resolve().parents[4]
    src_root = root / "packages" / "stackemic" / "src"
    pattern = re.compile(r"class\\s+\\w*(StackemicPlugin|ModelPlugin)\\b")
    for path in src_root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert pattern.search(text) is None, str(path)


def test_removed_metadata_hooks_are_not_referenced() -> None:
    root = Path(__file__).resolve().parents[4]
    package_root = root / "packages"
    for path in package_root.rglob("*.py"):
        rel = path.relative_to(package_root).as_posix()
        if "/tests/" in f"/{rel}":
            continue
        if "/build/" in f"/{rel}":
            continue
        text = path.read_text(encoding="utf-8")
        assert "adapter_metadata(" not in text, str(path)
        assert "plugin_metadata" not in text, str(path)


def test_no_forbidden_concrete_plugin_import_strings_in_core_adapter_docs() -> None:
    root = Path(__file__).resolve().parents[4]
    scan_roots = [
        root / "packages" / "stackemic" / "src",
        root / "packages" / "adapters",
        root / "packages" / "plugins",
        *_active_doc_roots(),
    ]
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
            for forbidden in FORBIDDEN_IMPORT_STRINGS:
                assert forbidden not in text, f"{forbidden} found in {path}"

    readme = (root / "README.md").read_text(encoding="utf-8")
    for forbidden in FORBIDDEN_IMPORT_STRINGS:
        assert forbidden not in readme, f"{forbidden} found in README.md"


def test_core_does_not_import_external_telemetry_package() -> None:
    root = Path(__file__).resolve().parents[4]
    core_src = root / "packages" / "stackemic" / "src" / "stackemic"
    for path in core_src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "stackemic.plugins.telemetry" not in text, str(path)


def test_runtime_and_core_do_not_import_concrete_plugin_packages() -> None:
    root = Path(__file__).resolve().parents[4]
    core_src = root / "packages" / "stackemic" / "src" / "stackemic"
    concrete_packages = [
        "stackemic.plugins.audit",
        "stackemic.plugins.auth",
        "stackemic.plugins.background",
        "stackemic.plugins.caching",
        "stackemic.plugins.events",
        "stackemic.plugins.logging",
        "stackemic.plugins.middleware",
        "stackemic.plugins.ratelimit",
        "stackemic.plugins.soft_delete",
        "stackemic.plugins.timestamps",
    ]
    guarded_roots = [
        core_src / "core",
        core_src / "runtime",
        core_src / "adapters",
        core_src / "plugins",
    ]
    import_pattern = re.compile(r"^\s*(from|import)\s+([A-Za-z0-9_\.]+)", re.MULTILINE)
    for guarded_root in guarded_roots:
        if not guarded_root.exists():
            continue
        for path in guarded_root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            for _kind, module_name in import_pattern.findall(text):
                for package in concrete_packages:
                    assert not (module_name == package or module_name.startswith(f"{package}.")), (
                        f"{package} import found in {path}"
                    )


def test_public_first_party_plugin_modules_do_not_use_dataclass_for_plugin_authoring() -> None:
    root = Path(__file__).resolve().parents[4]
    plugin_files = [
        root
        / "packages"
        / "plugins"
        / "telemetry"
        / "src"
        / "stackemic"
        / "plugins"
        / "telemetry"
        / "plugin.py",
        root
        / "packages"
        / "plugins"
        / "auth"
        / "src"
        / "stackemic"
        / "plugins"
        / "auth"
        / "plugin.py",
        root
        / "packages"
        / "plugins"
        / "auth"
        / "src"
        / "stackemic"
        / "plugins"
        / "auth"
        / "config.py",
        root
        / "packages"
        / "plugins"
        / "caching"
        / "src"
        / "stackemic"
        / "plugins"
        / "caching"
        / "plugin.py",
        root
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "plugins"
        / "builtin"
        / "audit"
        / "__init__.py",
        root
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "plugins"
        / "builtin"
        / "background"
        / "__init__.py",
        root
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "plugins"
        / "builtin"
        / "events"
        / "__init__.py",
        root
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "plugins"
        / "builtin"
        / "logging"
        / "__init__.py",
        root
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "plugins"
        / "builtin"
        / "middleware"
        / "__init__.py",
        root
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "plugins"
        / "builtin"
        / "ratelimit"
        / "__init__.py",
        root
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "plugins"
        / "builtin"
        / "soft_delete"
        / "__init__.py",
        root
        / "packages"
        / "stackemic"
        / "src"
        / "stackemic"
        / "plugins"
        / "builtin"
        / "timestamps"
        / "__init__.py",
        root
        / "packages"
        / "adapters"
        / "fastmcp"
        / "src"
        / "stackemic"
        / "adapters"
        / "fastmcp"
        / "plugin.py",
        root
        / "packages"
        / "adapters"
        / "fastmcp"
        / "src"
        / "stackemic"
        / "adapters"
        / "fastmcp"
        / "ingest.py",
    ]
    for path in plugin_files:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        assert "@dataclass" not in text, f"dataclass usage found in public plugin module: {path}"


def test_docsdoc_user_facing_docs_forbid_legacy_mcp_endpoint_paths() -> None:
    root = Path(__file__).resolve().parents[4]
    docsdoc_root = root / ".docsdoc" / "templates" / "user"
    for path in docsdoc_root.rglob("*.mdx"):
        text = path.read_text(encoding="utf-8")
        assert "self.ctx.mcp" not in text, f"legacy self.ctx.mcp path found in {path}"
        assert "self.capabilities.mcp" not in text, (
            f"legacy self.capabilities.mcp path found in {path}"
        )
