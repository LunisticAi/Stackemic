from __future__ import annotations

import tomllib
from pathlib import Path

from stackemic.adapters.sdk.testing import AdapterConformanceCase
from stackemic.packaging.distributions import release_line_specifier

RELEASE_LINE = release_line_specifier()


def test_cli_package_exports() -> None:
    import stackemic.adapters.cli

    package_root = Path(stackemic.adapters.cli.__file__).resolve().parent
    assert (package_root / "py.typed").is_file()
    from stackemic.adapters.cli import (
        CliCommandResult,
        CliInvocationError,
        TyperAdapter,
        current_cli_workspace,
    )

    assert TyperAdapter is stackemic.adapters.cli.TyperAdapter
    assert not hasattr(stackemic.adapters.cli, "CliAdapter")
    assert not hasattr(stackemic.adapters.cli, "TyperPlugin")
    assert TyperAdapter.output_kind == "server"
    assert TyperAdapter.name == "cli"
    assert not hasattr(stackemic.adapters.cli, "CliPlugin")
    assert CliInvocationError is stackemic.adapters.cli.CliInvocationError
    assert not hasattr(stackemic.adapters.cli, "CliCommand")
    assert CliCommandResult is stackemic.adapters.cli.CliCommandResult
    assert callable(current_cli_workspace)
    assert not hasattr(stackemic.adapters.cli, "CLIEndpoint")
    assert not hasattr(stackemic.adapters.cli, "CLIHiddenArgument")
    assert set(stackemic.adapters.cli.__all__) == {
        "TyperAdapter",
        "CliCommandResult",
        "CliInvocationError",
        "current_cli_workspace",
    }

    assert (
        AdapterConformanceCase(
            adapter_factory=TyperAdapter,
            client_factory=lambda server: server,
            supports_streaming=False,
            output_kind="server",
        ).supports_streaming
        is False
    )


def test_cli_package_dependency_contract() -> None:
    pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    dependencies = tuple(pyproject["project"].get("dependencies", ()))
    assert f"stackemic-core{RELEASE_LINE}" in dependencies
    assert any(req.startswith("typer") for req in dependencies)
    assert any(req.startswith("rich") for req in dependencies)
    assert not any(req.startswith("fastapi") for req in dependencies)
    assert not any(req.startswith("starlette") for req in dependencies)
    assert not any(req.startswith("uvicorn") for req in dependencies)
    assert not any(req.startswith("fastmcp") for req in dependencies)


def test_cli_package_metadata_contract() -> None:
    pyproject_path = Path(__file__).resolve().parents[1] / "pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))

    entry_points = pyproject["project"].get("entry-points", {})
    assert "stackemic.adapters" in entry_points
    assert (
        entry_points["stackemic.adapters"]["cli"] == "stackemic.adapters.cli.adapter:TyperAdapter"
    )

    setuptools = pyproject["tool"]["setuptools"]
    assert set(setuptools["packages"]) == {
        "stackemic.adapters.cli",
        "stackemic.adapters.cli.projection",
        "stackemic.adapters.cli.runtime",
    }
    assert setuptools["package-dir"] == {"stackemic.adapters.cli": "src"}

    pkg_data = pyproject["tool"]["setuptools"].get("package-data", {})
    assert "stackemic.adapters.cli" in pkg_data
    assert "py.typed" in pkg_data["stackemic.adapters.cli"]


def test_public_decorator_is_absent() -> None:
    import importlib
    import importlib.util

    package = importlib.import_module("stackemic.adapters.cli")
    assert not hasattr(package, "CLI")
    assert importlib.util.find_spec("stackemic.adapters.cli.decorators") is None
