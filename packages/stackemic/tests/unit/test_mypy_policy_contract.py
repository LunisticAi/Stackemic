from __future__ import annotations

import configparser
import tomllib
from pathlib import Path

STRICT_MODULES = {
    "stackemic.runtime.internal.devtools",
    "stackemic.runtime.services.sessions.config",
    "stackemic.adapters.starlette.builder",
    "stackemic.adapters.starlette.internal_routes",
    "stackemic.plugins.telemetry.instrumentor",
    "stackemic.core.methods.state.runtime.planning",
    "stackemic.runtime.internal.health",
    "stackemic.core.execution.policies",
    "stackemic.core.execution.policies.*",
    "stackemic.core.execution.policies.auth",
    "stackemic.core.execution.policies.contracts",
    "stackemic.core.execution.policies.engine",
    "stackemic.core.execution.policies.events",
    "stackemic.core.execution.policies.normalize",
    "stackemic.core.execution.policies.rate_limit",
    "stackemic.core.execution.policies.validation",
    "stackemic.storage.policy",
    "stackemic.storage.upload",
    "stackemic.storage.backends.memory",
    "stackemic.storage.backends.s3",
    "stackemic.tooling.commands.loader",
    "stackemic.tooling.commands.catalog.command",
    "stackemic.tooling.commands.generate",
    "stackemic.tooling.commands.run",
    "stackemic.tooling.commands.validate",
}

TOUCHED_TYPED_MODULES = {
    "stackemic.plugins.auth.providers.jwt",
    "stackemic.adapters.starlette.internal_routes",
    "stackemic.runtime.boot.schema_startup",
    "stackemic.runtime.boot.seeding",
    "stackemic.runtime.http.request_logging",
}


def test_mypy_checks_configured_sources_without_following_dependency_implementations() -> None:
    root = Path(__file__).resolve().parents[4]

    with (root / "pyproject.toml").open("rb") as handle:
        pyproject = tomllib.load(handle)  # type: ignore[arg-type]

    mypy = pyproject["tool"]["mypy"]
    assert mypy["follow_imports"] == "skip"
    assert mypy["files"] == [
        "packages/stackemic/src",
        "packages/tooling/language-server/src",
        "packages/tooling/mcp-server/src",
    ]


def test_mypy_policy_keeps_touched_modules_strict() -> None:
    root = Path(__file__).resolve().parents[4]

    with (root / "pyproject.toml").open("rb") as handle:
        pyproject = tomllib.load(handle)  # type: ignore[arg-type]

    if pyproject["tool"]["mypy"].get("disallow_untyped_defs") is True:
        return

    overrides = pyproject["tool"]["mypy"].get("overrides", [])
    strict_override_modules: set[str] = set()
    escaped_modules: set[str] = set()

    for override in overrides:
        modules = set(override.get("module", []) or [])
        if override.get("disallow_untyped_defs") is True:
            strict_override_modules |= modules
        if override.get("disable_error_code"):
            escaped_modules |= modules & STRICT_MODULES
            for module_name in TOUCHED_TYPED_MODULES:
                assert module_name not in modules, (
                    f"{module_name} must not use broad mypy disable overrides"
                )

    for module_name in STRICT_MODULES:
        if module_name in strict_override_modules:
            continue
        parent_match = any(
            module_name.startswith(candidate + ".") for candidate in strict_override_modules
        )
        assert parent_match, f"missing strict mypy coverage for {module_name}"
    assert not escaped_modules


def test_mypy_policy_script_targets_strict_modules() -> None:
    root = Path(__file__).resolve().parents[4]
    script = (root / "tools/check_mypy_policy.py").read_text(encoding="utf-8")

    for module_name in sorted(STRICT_MODULES):
        assert module_name in script


def test_mypy_policy_rejects_child_policy_module_escape() -> None:
    from tools.check_mypy_policy import forbidden_strict_modules

    assert forbidden_strict_modules({"stackemic.core.execution.policies.engine"}) == {
        "stackemic.core.execution.policies.engine"
    }


def test_mypy_overrides_do_not_reference_removed_method_state_modules() -> None:
    root = Path(__file__).resolve().parents[4]
    with (root / "pyproject.toml").open("rb") as handle:
        pyproject = tomllib.load(handle)  # type: ignore[arg-type]

    overrides = pyproject["tool"]["mypy"].get("overrides", [])
    modules: set[str] = set()
    for override in overrides:
        modules |= set(override.get("module", []) or [])

    for legacy_module in (
        "stackemic.core.method_state.analyzer",
        "stackemic.core.method_state.handlers",
        "stackemic.core.method_state.planner",
    ):
        assert legacy_module not in modules


def test_operational_mypy_profile_covers_release_critical_python() -> None:
    root = Path(__file__).resolve().parents[4]
    config = configparser.ConfigParser()
    loaded = config.read(root / "mypy-operations.ini")

    assert loaded
    mypy = config["mypy"]
    configured_paths = {path.strip() for path in mypy["files"].split(",") if path.strip()}
    assert {"tools", "deploy", "examples/production_baseline/src"} <= configured_paths
    assert mypy.getboolean("check_untyped_defs")
    assert mypy.getboolean("disallow_untyped_defs")
    assert mypy.getboolean("warn_return_any")
    assert "disable_error_code" not in mypy


def test_release_validation_runs_operational_mypy_profile() -> None:
    root = Path(__file__).resolve().parents[4]
    makefile = (root / "Makefile").read_text(encoding="utf-8")
    workflow = (root / ".github/workflows/reusable-validate.yml").read_text(encoding="utf-8")

    command = "mypy --config-file mypy-operations.ini"
    assert command in makefile
    assert command in workflow
    assert "release-operations-typecheck:" in workflow
