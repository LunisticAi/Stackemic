from __future__ import annotations

import ast
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = PACKAGE_ROOT / "src" / "stackemic"


REQUIRED_TOP_LEVEL_DIRS = {
    "core",
    "runtime",
    "adapters",
    "plugins",
    "tooling",
    "client",
    "query",
    "resilience",
    "storage",
    "stream",
    "websocket",
}

FORBIDDEN_LEGACY_TOP_LEVEL = {
    "instance.py",
    "cli.py",
    "telemetry",
    "testing",
    "migrations",
    "freeze",
    "dev",
    "mixins",
    "subsystems",
    "capabilities",
}

REQUIRED_STACK_DECOMPOSITION_MODULES = {
    "stack.py",
    "surface_registry.py",
    "config_builder.py",
    "interface_tree.py",
    "artefact.py",
    "constellation.py",
    "hybrid.py",
}

REQUIRED_CORE_OWNER_PACKAGES = {
    "context",
    "contracts",
    "errors",
    "execution",
    "factories",
    "identity",
    "models",
    "schema",
    "session",
    "stacks",
}

FORBIDDEN_LEGACY_CORE_METHOD_DIRS = {
    "method_contract",
    "method_state",
    "modes",
}

FORBIDDEN_FLAT_METHOD_STATE_MODULES = {
    "analyzer.py",
    "analyzer_bindings.py",
    "analyzer_calls.py",
    "analyzer_diagnostics.py",
    "analyzer_shared.py",
    "dispatcher.py",
    "executor.py",
    "expression_eval.py",
    "expression_types.py",
    "handlers.py",
    "inactive_reasons.py",
    "method_graph.py",
    "planner.py",
    "runtime_planning.py",
    "safety.py",
    "scheduler.py",
    "store.py",
}

RUNTIME_ROOT = SRC_ROOT / "runtime"

REQUIRED_RUNTIME_SUB_PACKAGES = {
    "boot",
    "codegen",
    "http",
    "internal",
    "services",
    "serve",
    "plugins",
    "devtools",
}

REQUIRED_RUNTIME_MODULES = {
    "__init__.py",
    "stackemic.py",
}

FORBIDDEN_FLAT_RUNTIME_MODULES = {
    "adapter_outputs.py",
    "artefact_catalog.py",
    "assembly.py",
    "auth_wiring.py",
    "cors.py",
    "database_config.py",
    "default_plugins.py",
    "devtools.py",
    "factory_resolution.py",
    "health.py",
    "hotswaps.py",
    "internal_errors.py",
    "middleware.py",
    "middleware_normalization.py",
    "options_normalization.py",
    "plugin_normalization.py",
    "registration.py",
    "request_logging.py",
    "runtime_identity.py",
    "runtime_tools.py",
    "runtime_cache.py",
    "schema_startup.py",
    "security_headers.py",
    "seed_wiring.py",
    "seeding.py",
    "session_config.py",
    "session_leases.py",
    "stackemic_initialization.py",
    "watchers.py",
    "factory_refresh.py",
}

FORBIDDEN_LEGACY_RUNTIME_DIRS = {
    "app",
    "bootstrap",
    "config",
    "lifecycle",
    "schema_management",
    "sessions",
    "artifacts",
    "catalog",
    "topology",
}

README_EXEMPT_NAMESPACE_DIRS = {
    ("adapters",),
    ("plugins",),
    ("plugins", "extra"),
}


def _iter_module_directories() -> list[Path]:
    directories: list[Path] = [SRC_ROOT]
    for path in SRC_ROOT.rglob("*"):
        if not path.is_dir():
            continue
        relative_parts = set(path.relative_to(SRC_ROOT).parts)
        if "__pycache__" in relative_parts:
            continue
        if ".tldr" in relative_parts:
            continue
        if "mixins" in relative_parts:
            continue
        if path.relative_to(SRC_ROOT).parts in README_EXEMPT_NAMESPACE_DIRS:
            continue
        # Packaged agent skills are data that setup copies into coding agents as they are:
        # tooling/skills has a README, each skill folder holds only its SKILL.md.
        if (
            path.relative_to(SRC_ROOT).parts[:2] == ("tooling", "skills")
            and path.parent.name == "skills"
        ):
            continue
        directories.append(path)
    return sorted(directories)


def test_required_top_level_layout_exists() -> None:
    for name in REQUIRED_TOP_LEVEL_DIRS:
        assert (SRC_ROOT / name).is_dir(), f"Missing required directory: {name}"


def test_legacy_top_level_layout_removed() -> None:
    for name in FORBIDDEN_LEGACY_TOP_LEVEL:
        assert not (SRC_ROOT / name).exists(), f"Legacy root entry still exists: {name}"


def test_plugins_follow_directory_convention() -> None:
    plugins_root = SRC_ROOT / "plugins"
    plugin_dirs = [
        path
        for path in plugins_root.iterdir()
        if path.is_dir()
        and not path.name.startswith("__")
        and path.name
        not in {
            "base",
            "builtin",
            "extra",
        }
    ]

    for plugin_dir in plugin_dirs:
        assert (plugin_dir / "__init__.py").is_file(), f"Missing __init__.py in {plugin_dir.name}"
        assert (plugin_dir / "plugin.py").is_file(), f"Missing plugin.py in {plugin_dir.name}"
        assert (plugin_dir / "README.md").is_file(), f"Missing README.md in {plugin_dir.name}"


def test_inferred_methods_namespace_is_removed() -> None:
    assert not (SRC_ROOT / "core" / "methods").exists()


def test_core_root_contains_only_namespace_files() -> None:
    core_root = SRC_ROOT / "core"
    root_python_files = {
        path.name for path in core_root.iterdir() if path.is_file() and path.suffix == ".py"
    }
    assert root_python_files <= {"__init__.py"}


def test_core_owner_packages_and_split_packages_exist() -> None:
    core_root = SRC_ROOT / "core"
    for name in REQUIRED_CORE_OWNER_PACKAGES:
        owner = core_root / name
        assert owner.is_dir(), f"Missing core owner package: {name}"
        assert (owner / "README.md").is_file(), f"Missing README.md in core/{name}"

    for owner in (
        core_root / "contracts" / "typing",
        core_root / "execution" / "policies",
        SRC_ROOT / "security" / "redaction",
    ):
        assert (owner / "__init__.py").is_file(), f"Missing __init__.py in {owner}"
        assert (owner / "README.md").is_file(), f"Missing README.md in {owner}"


def test_split_package_initializers_do_not_forward_private_symbols() -> None:
    core_root = SRC_ROOT / "core"
    initializers = (
        core_root / "contracts" / "typing" / "__init__.py",
        core_root / "execution" / "policies" / "__init__.py",
        SRC_ROOT / "security" / "redaction" / "__init__.py",
    )
    for initializer in initializers:
        tree = ast.parse(initializer.read_text(encoding="utf-8"), filename=str(initializer))
        private_imports = [
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
            if alias.name.startswith("_")
        ]
        assert private_imports == [], (
            f"Private imports forwarded by {initializer}: {private_imports}"
        )


def test_stack_factory_has_decomposed_modules() -> None:
    stacks_root = SRC_ROOT / "core" / "stacks"
    for module_name in REQUIRED_STACK_DECOMPOSITION_MODULES:
        assert (stacks_root / module_name).is_file(), (
            f"Missing stack decomposition module: {module_name}"
        )


def test_adapter_sdk_internal_surface_is_a_package() -> None:
    internal_surface = SRC_ROOT / "adapters" / "sdk" / "internal_surface"
    assert internal_surface.is_dir()
    assert (internal_surface / "__init__.py").is_file()


def test_legacy_core_method_layout_removed() -> None:
    core_root = SRC_ROOT / "core"
    for relative in FORBIDDEN_LEGACY_CORE_METHOD_DIRS:
        assert not (core_root / relative).exists(), (
            f"Legacy core method directory still exists: {relative}"
        )


def test_flat_method_state_implementation_modules_removed() -> None:
    state_root = SRC_ROOT / "core" / "methods" / "state"
    for module_name in FORBIDDEN_FLAT_METHOD_STATE_MODULES:
        assert not (state_root / module_name).exists(), (
            f"Flat method-state module still exists: {module_name}"
        )


def test_every_module_directory_has_readme() -> None:
    missing: list[str] = []

    for directory in _iter_module_directories():
        readme_path = directory / "README.md"
        if not readme_path.is_file():
            missing.append(str(directory.relative_to(SRC_ROOT)))

    assert not missing, "Missing README.md in module directories:\n" + "\n".join(missing)


def test_runtime_sub_packages_exist() -> None:
    for name in REQUIRED_RUNTIME_SUB_PACKAGES:
        dir_path = RUNTIME_ROOT / name
        assert dir_path.is_dir(), f"Missing runtime sub-package directory: {name}"
        assert (dir_path / "__init__.py").is_file(), f"Missing __init__.py in runtime/{name}"


def test_required_runtime_modules_exist() -> None:
    for name in REQUIRED_RUNTIME_MODULES:
        assert (RUNTIME_ROOT / name).is_file(), f"Missing essential runtime module: {name}"


def test_flat_runtime_cache_module_removed() -> None:
    for name in FORBIDDEN_FLAT_RUNTIME_MODULES:
        assert not (RUNTIME_ROOT / name).exists(), f"Flat runtime module still exists: {name}"


def test_legacy_runtime_packages_removed() -> None:
    for name in FORBIDDEN_LEGACY_RUNTIME_DIRS:
        assert not (RUNTIME_ROOT / name).exists(), f"Legacy runtime package still exists: {name}"
