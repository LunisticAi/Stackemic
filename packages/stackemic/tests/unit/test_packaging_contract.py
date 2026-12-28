from __future__ import annotations

import json
import tomllib
from pathlib import Path


def test_single_version_and_license_contract() -> None:
    root = Path(__file__).resolve().parents[4]

    with (root / "packages/stackemic/pyproject.toml").open("rb") as handle:
        pyproject = tomllib.load(handle)  # type: ignore[arg-type]

    with (root / "packages/clients/typescript/package.json").open("r", encoding="utf-8") as handle:
        typescript = json.load(handle)

    with (root / "packages/apps/devtools/package.json").open("r", encoding="utf-8") as handle:
        devtools = json.load(handle)

    with (root / "packages/apps/vscode/package.json").open("r", encoding="utf-8") as handle:
        vscode = json.load(handle)

    lsp = tomllib.loads(
        (root / "packages/tooling/language-server/pyproject.toml").read_text(encoding="utf-8")
    )
    with (root / "packages/stackemic/src/stackemic/version.py").open(
        "r", encoding="utf-8"
    ) as handle:
        version_source = handle.read()

    assert "__version__ = " in version_source

    project_version = pyproject["project"]["version"]
    assert (
        project_version
        == typescript["version"]
        == devtools["version"]
        == vscode["version"]
        == lsp["project"]["version"]
    )

    from stackemic import __version__

    assert __version__ == project_version
    assert typescript["license"] == pyproject["project"]["license"] == "MPL-2.0"
    assert "LICENSE" in typescript["files"]
    assert (root / "LICENSE").exists()


def test_plugin_package_dependency_ownership_contract() -> None:
    root = Path(__file__).resolve().parents[4]

    def load_toml(path: Path) -> dict:
        with path.open("rb") as handle:
            return tomllib.load(handle)  # type: ignore[arg-type]

    core = load_toml(root / "packages/stackemic/pyproject.toml")
    auth = load_toml(root / "packages/plugins/auth/pyproject.toml")
    caching = load_toml(root / "packages/plugins/caching/pyproject.toml")

    core_deps = set(core["project"].get("dependencies", []))
    assert not any(dep.startswith("stackemic-auth") for dep in core_deps)
    assert not any(dep.startswith("stackemic-caching") for dep in core_deps)
    assert not any(dep.startswith("stackemic-telemetry") for dep in core_deps)
    assert not any(dep.startswith("stackemic-audit") for dep in core_deps)
    assert not any(dep.startswith("stackemic-background") for dep in core_deps)
    assert not any(dep.startswith("stackemic-events") for dep in core_deps)
    assert not any(dep.startswith("stackemic-logging") for dep in core_deps)
    assert not any(dep.startswith("stackemic-middleware") for dep in core_deps)
    assert not any(dep.startswith("stackemic-ratelimit") for dep in core_deps)
    assert not any(dep.startswith("stackemic-soft-delete") for dep in core_deps)
    assert not any(dep.startswith("stackemic-timestamps") for dep in core_deps)
    assert not any(dep.startswith("stackemic-commands") for dep in core_deps)
    assert not any(dep.startswith("stackemic-files") for dep in core_deps)
    assert not any(dep.startswith("stackemic-git") for dep in core_deps)
    assert not any(dep.startswith("stackemic-projects") for dep in core_deps)
    assert not any(dep.startswith("PyJWT") for dep in core_deps)
    assert not any(dep.startswith("bcrypt") for dep in core_deps)
    assert not any(dep.startswith("structlog") for dep in core_deps)

    auth_deps = set(auth["project"].get("dependencies", []))
    assert any(dep.startswith("stackemic-core>=") for dep in auth_deps)
    assert any(dep.startswith("PyJWT") for dep in auth_deps)
    assert any(dep.startswith("bcrypt") for dep in auth_deps)

    caching_extras = caching["project"].get("optional-dependencies", {})
    assert any(dep.startswith("redis") for dep in caching_extras["redis"])


def test_plugin_packages_define_typed_entrypoints() -> None:
    root = Path(__file__).resolve().parents[4]
    packages = [
        "stackemic-auth",
        "stackemic-caching",
        "stackemic-idempotency",
        "stackemic-telemetry",
    ]
    for package_name in packages:
        package_dir = package_name.removeprefix("stackemic-")
        package_root = root / "packages/plugins" / package_dir
        with (package_root / "pyproject.toml").open("rb") as handle:
            data = tomllib.load(handle)  # type: ignore[arg-type]
        entry_points = data["project"].get("entry-points", {})
        assert "stackemic.plugins" in entry_points
        import_pkg = package_name.removeprefix("stackemic-").replace("-", "_")
        assert (package_root / "src" / "py.typed").exists()
        package_name = f"stackemic.plugins.{import_pkg}"
        assert data["tool"]["setuptools"]["package-dir"] == {package_name: "src"}
        assert package_name in data["tool"]["setuptools"]["packages"]


def test_mypy_extension_inventory_matches_flat_package_owners() -> None:
    from tools.run_mypy import EXTENSION_PACKAGES

    root = Path(__file__).resolve().parents[4]
    expected: set[tuple[str, str]] = set()
    manifests = list((root / "packages" / "adapters").glob("*/pyproject.toml"))
    manifests += list((root / "packages" / "plugins").glob("*/pyproject.toml"))
    manifests += list((root / "packages" / "orbits").glob("*/pyproject.toml"))
    for manifest_path in manifests:
        with manifest_path.open("rb") as handle:
            data = tomllib.load(handle)  # type: ignore[arg-type]
        package_dir = data["tool"]["setuptools"]["package-dir"]
        assert len(package_dir) == 1
        package_name, source = next(iter(package_dir.items()))
        expected.add(
            (package_name, str(manifest_path.parent / source).removeprefix(str(root) + "/"))
        )

    assert len(expected) == 25
    assert set(EXTENSION_PACKAGES) == expected


def test_mypy_extension_targets_include_nested_modules(tmp_path: Path) -> None:
    from tools.run_mypy import _extension_targets

    for relative in (
        Path("stackemic/adapters/fastapi/request.py"),
        Path("stackemic/plugins/audit/plugin.py"),
    ):
        source = tmp_path / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("", encoding="utf-8")

    assert set(_extension_targets(tmp_path)) == {
        "stackemic/adapters/fastapi/request.py",
        "stackemic/plugins/audit/plugin.py",
    }


def test_each_plugin_capability_has_own_workspace_member() -> None:
    root = Path(__file__).resolve().parents[4]
    plugin_packages = [
        "audit",
        "events",
        "logging",
        "middleware",
        "ratelimit",
        "soft_delete",
        "timestamps",
        "auth",
        "caching",
        "idempotency",
        "telemetry",
    ]
    for package_dir in plugin_packages:
        assert (root / "packages" / "plugins" / package_dir / "pyproject.toml").exists()
