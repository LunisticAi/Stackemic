from __future__ import annotations

import json
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from stackemic import __version__
from stackemic.packaging.distributions import release_line_specifier

RELEASE_LINE = release_line_specifier()


def test_lockfiles_present_and_python_publish_dependencies_are_bounded() -> None:
    root = Path(__file__).resolve().parents[4]

    assert (root / "uv.lock").exists()
    assert (root / "packages/clients/typescript/package-lock.json").exists()
    assert (root / "packages/apps/devtools/package-lock.json").exists()
    assert (root / "packages/apps/vscode/package-lock.json").exists()
    assert (root / "examples/minimal_app/frontend/package-lock.json").exists()

    minimal_frontend = json.loads(
        (root / "examples/minimal_app/frontend/package.json").read_text(encoding="utf-8")
    )
    assert minimal_frontend["version"] == "0.0.0"

    for path in (
        root / "packages/clients/typescript/package.json",
        root / "packages/apps/devtools/package.json",
        root / "packages/apps/vscode/package.json",
        root / "examples/minimal_app/frontend/package.json",
    ):
        data = json.loads(path.read_text(encoding="utf-8"))
        for version in (data.get("dependencies") or {}).values():
            assert not str(version).startswith("^")
            assert not str(version).startswith("~")

    pyproject_path = root / "packages/stackemic/pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = pyproject["project"]
    all_requirements = list(project.get("dependencies", []))
    for requirements in (project.get("optional-dependencies") or {}).values():
        all_requirements.extend(requirements)

    for requirement in all_requirements:
        parsed = Requirement(str(requirement))
        operators = {specifier.operator for specifier in parsed.specifier}
        assert "==" not in operators
        assert ">=" in operators
        assert operators & {"<", "<="}
        assert "^" not in str(requirement)
        assert "~" not in str(requirement)

    rendered = pyproject_path.read_text(encoding="utf-8")
    assert "sqlalchemy>=2.1.8,<3" in rendered
    assert "pydantic>=2.14.3,<3" in rendered
    assert "pydantic-settings>=2.16.2,<3" in rendered
    assert "anyio>=4.16.0,<5" in rendered
    # Stackemic owns its security headers, so no header library is a dependency.
    assert all(Requirement(str(requirement)).name != "secure" for requirement in all_requirements)
    assert "uvicorn>=0.54.0,<1" in rendered
    dependencies = set(project.get("dependencies", []))
    optional_dependencies = project.get("optional-dependencies", {})
    for plugin_package in (
        f"stackemic-auth{RELEASE_LINE}",
        f"stackemic-caching{RELEASE_LINE}",
        f"stackemic-telemetry{RELEASE_LINE}",
    ):
        assert plugin_package not in dependencies
    for folded_plugin_package in (
        "stackemic-audit>=0.1,<0.2",
        "stackemic-background>=0.1,<0.2",
        "stackemic-events>=0.1,<0.2",
        "stackemic-logging>=0.1,<0.2",
        "stackemic-middleware>=0.1,<0.2",
        "stackemic-ratelimit>=0.1,<0.2",
        "stackemic-soft-delete>=0.1,<0.2",
        "stackemic-timestamps>=0.1,<0.2",
    ):
        assert folded_plugin_package not in dependencies
    assert f"stackemic-starlette{RELEASE_LINE}" not in dependencies
    assert set(optional_dependencies) == {
        "dev",
        "network",
        "setup",
        "openai",
        "transformers",
        "sentence-transformers",
    }
    assert optional_dependencies["openai"] == ["openai>=3.49.0,<4"]
    assert optional_dependencies["transformers"] == ["transformers>=5.22.2,<6", "torch>=2.6,<3"]
    assert optional_dependencies["sentence-transformers"] == [
        "sentence-transformers>=6.3.0,<7",
        "torch>=2.6,<3",
    ]
    assert optional_dependencies["network"] == ["cryptography>=50.0.2,<51"]
    # setmyvibe writes the agent configuration for setup; the core runtime never imports it.
    assert optional_dependencies["setup"] == [
        "rich>=15.0.0,<16",
        "questionary>=2.1.1,<3",
        "setmyvibe>=0.3.2,<0.4",
    ]

    installation_path = root / "packages/distributions/stackemic/pyproject.toml"
    installation = tomllib.loads(installation_path.read_text(encoding="utf-8"))["project"]
    installation_extras = installation["optional-dependencies"]
    # `uvx stackemic setup` must already have the styled interface: no second environment.
    assert f"stackemic-core[setup]=={__version__}" in installation["dependencies"]
    assert installation_extras["starlette"] == [f"stackemic-starlette{RELEASE_LINE}"]
    assert installation_extras["fastapi"] == [f"stackemic-fastapi{RELEASE_LINE}"]
    assert installation_extras["mcp"] == [f"stackemic-fastmcp{RELEASE_LINE}"]
    assert "compression" in installation_extras
    assert 'requires-python = ">=3.11"' in rendered
    assert "passlib[bcrypt]" not in rendered
    assert "opentelemetry-api" not in rendered
    assert "opentelemetry-sdk" not in rendered


def test_official_plugin_dependencies_are_one_way() -> None:
    root = Path(__file__).resolve().parents[4]
    core = tomllib.loads((root / "packages/stackemic/pyproject.toml").read_text(encoding="utf-8"))
    core_names = {Requirement(str(item)).name for item in core["project"].get("dependencies", [])}
    plugin_names = {
        "stackemic-auth",
        "stackemic-caching",
        "stackemic-telemetry",
        "stackemic-lancedb",
        "stackemic-sqlite-vectors",
    }
    assert core_names.isdisjoint(plugin_names)

    package_roots = {
        "auth": "packages/plugins/auth",
        "caching": "packages/plugins/caching",
        "telemetry": "packages/plugins/telemetry",
        "lancedb": "packages/adapters/lancedb",
        "sqlite_vectors": "packages/adapters/sqlite_vectors",
    }
    for directory, package_root in package_roots.items():
        plugin = tomllib.loads((root / package_root / "pyproject.toml").read_text(encoding="utf-8"))
        requirements = {
            Requirement(str(item)).name for item in plugin["project"].get("dependencies", [])
        }
        assert "stackemic-core" in requirements
        assert requirements.isdisjoint(plugin_names - {plugin["project"]["name"]})


def test_official_plugins_are_optional_in_distribution_diagnostics() -> None:
    from stackemic.packaging.distributions import OFFICIAL_DISTRIBUTIONS

    required_by_name = {item.name: item.required for item in OFFICIAL_DISTRIBUTIONS}
    for plugin_name in (
        "stackemic-auth",
        "stackemic-caching",
        "stackemic-telemetry",
    ):
        assert required_by_name[plugin_name] is False


def test_telemetry_dependency_owned_by_plugin_package() -> None:
    root = Path(__file__).resolve().parents[4]
    telemetry_pyproject_path = root / "packages/plugins/telemetry/pyproject.toml"
    telemetry_pyproject = tomllib.loads(telemetry_pyproject_path.read_text(encoding="utf-8"))
    dependencies = [str(dep) for dep in telemetry_pyproject["project"].get("dependencies", [])]
    assert any(dep.startswith("stackemic-core>=") for dep in dependencies)
    assert any(dep.startswith("opentelemetry-api>=") for dep in dependencies)
    assert any(dep.startswith("opentelemetry-sdk>=") for dep in dependencies)


def test_auth_dependencies_owned_by_auth_plugin_package() -> None:
    root = Path(__file__).resolve().parents[4]
    auth_pyproject_path = root / "packages/plugins/auth/pyproject.toml"
    rendered = auth_pyproject_path.read_text(encoding="utf-8")
    assert "PyJWT[crypto]>=2.15.1,<3" in rendered
    assert "bcrypt>=5.0.0,<6" in rendered


def test_release_version_alignment_script_remains_authoritative() -> None:
    root = Path(__file__).resolve().parents[4]
    script = (root / "tools/check_release_versions.py").read_text(encoding="utf-8")
    assert "pyproject.toml" in script
    assert "packages/clients/typescript/package.json" in script
    assert "packages/apps/devtools/package.json" in script


def test_dependency_governance_workflow_enforces_python_publish_ranges_and_license_checks() -> None:
    root = Path(__file__).resolve().parents[4]
    workflow = (root / ".github/workflows/dependency-governance.yml").read_text(encoding="utf-8")
    assert "schedule:" in workflow
    assert "tools/check_release_packages.py --metadata-only" in workflow
    assert "uv export --locked --all-extras --no-hashes" in workflow
    assert (
        "pip-audit -r build/requirements-audit.txt --skip-editable --no-deps --disable-pip"
        in workflow
    )
    assert "uvx --from pip-audit" not in workflow
    assert "report_outdated()" in workflow
    assert 'if [ "$exit_code" -gt 1 ]; then' in workflow
    assert "UV_PROJECT_ENVIRONMENT=build/sbom-venv uv sync --locked" in workflow
    assert "cyclonedx-py environment build/sbom-venv/bin/python" in workflow
    assert "tools/check_dependency_licenses.py" in workflow
    assert ".github/dependency-license-allowlist.txt" in workflow
    assert ".github/dependency-license-overrides.json" in workflow
    assert ".github/dependency-license-copyleft-exceptions.json" in workflow


def test_stacked_lsp_python_dependencies_are_bounded():
    root = Path(__file__).resolve().parents[4]
    lsp = root / "packages" / "tooling" / "language-server" / "pyproject.toml"
    with lsp.open("rb") as handle:
        data = tomllib.load(handle)
    for req in data["project"]["dependencies"]:
        r = str(req)
        assert ">=" in r
        assert "<" in r
        assert "^" not in r
        assert "~" not in r
