#!/usr/bin/env python3
"""Guardrail: forbid global mypy disable_error_code in pyproject.toml."""

from __future__ import annotations

import configparser
import pathlib
import tomllib

FORBIDDEN_STRICT_MODULES = {
    "stackemic.runtime.internal.devtools",
    "stackemic.runtime.stackemic",
    "stackemic.runtime.services.sessions.config",
    "stackemic.adapters.starlette.builder",
    "stackemic.adapters.starlette.internal_routes",
    "stackemic.plugins.telemetry.instrumentor",
    "stackemic.tooling.commands.migration_rendering",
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
    "stackemic.plugins.auth.providers.jwt",
    "stackemic.plugins.logging",
}
REQUIRED_OPERATION_PATHS = {"tools", "deploy", "examples/production_baseline/src"}


def forbidden_strict_modules(modules: set[str]) -> set[str]:
    """Return strict modules that must not receive broad mypy escapes."""

    return modules & FORBIDDEN_STRICT_MODULES


def main() -> int:
    config_path = pathlib.Path("pyproject.toml")
    pyproject_text = config_path.read_text(encoding="utf-8")

    data = tomllib.loads(pyproject_text)
    tool_cfg = data.get("tool", {})
    mypy_cfg = tool_cfg.get("mypy", {})
    global_disables = mypy_cfg.get("disable_error_code", [])

    if global_disables:
        print(f"Global mypy disable_error_code is forbidden: {global_disables}")
        return 1

    operations_path = pathlib.Path("mypy-operations.ini")
    operations = configparser.ConfigParser()
    if not operations.read(operations_path):
        print(f"Operational mypy profile is missing: {operations_path}")
        return 1
    if "mypy" not in operations:
        print(f"Operational mypy profile has no [mypy] section: {operations_path}")
        return 1
    operation_config = operations["mypy"]
    configured_paths = {
        path.strip() for path in operation_config.get("files", "").split(",") if path.strip()
    }
    missing_paths = REQUIRED_OPERATION_PATHS - configured_paths
    if missing_paths:
        print(f"Operational mypy profile misses paths: {sorted(missing_paths)}")
        return 1
    for option in ("check_untyped_defs", "disallow_untyped_defs", "warn_return_any"):
        if not operation_config.getboolean(option, fallback=False):
            print(f"Operational mypy profile must enable {option}")
            return 1
    if operation_config.get("disable_error_code", "").strip():
        print("Operational mypy profile cannot disable errors globally")
        return 1

    overrides = data.get("tool", {}).get("mypy", {}).get("overrides", [])
    for override in overrides:
        disabled = set(override.get("disable_error_code", []) or [])
        modules = set(override.get("module", []) or [])
        forbidden = forbidden_strict_modules(modules) if disabled else set()
        if forbidden:
            print(f"Forbidden mypy escape for strict modules: {sorted(forbidden)}")
            return 1

    print("Mypy policy check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
