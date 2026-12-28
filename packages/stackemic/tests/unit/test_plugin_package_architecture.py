from __future__ import annotations

import ast
import tomllib
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[4]
PLUGIN_ROOT = ROOT / "packages" / "plugins"


# Application packages under packages/plugins: no entry point, and they ship data files.
_APPLICATION_PACKAGES = frozenset({"push"})


def _manifests() -> tuple[Path, ...]:
    return tuple(
        sorted(
            path
            for path in PLUGIN_ROOT.glob("*/pyproject.toml")
            if path.parent.name not in _APPLICATION_PACKAGES
        )
    )


def _load_manifest(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _package_name(owner: Path) -> str:
    return f"stackemic.plugins.{owner.name}"


def _setuptools_config(manifest: dict[str, Any], owner: Path) -> dict[str, Any]:
    setuptools = manifest.get("tool", {}).get("setuptools", {})
    assert isinstance(setuptools, dict), f"{owner}: missing setuptools configuration"
    return setuptools


def _source_root(owner: Path, manifest: dict[str, Any]) -> tuple[str, Path]:
    package_name = _package_name(owner)
    package_dir = _setuptools_config(manifest, owner).get("package-dir")
    assert package_dir == {package_name: "src"}, (
        f"{owner}: plugin package-dir must map only {package_name!r} to src"
    )
    source_root = owner / "src"
    assert source_root.is_dir(), f"{owner}: missing src root"
    assert not (source_root / "stackemic").exists(), (
        f"{owner}: redundant nested stackemic source tree under src"
    )
    assert (source_root / "__init__.py").is_file(), f"{owner}: missing package __init__.py"
    assert (source_root / "py.typed").is_file(), f"{owner}: missing py.typed"
    return package_name, source_root


def _expected_packages(package_name: str, source_root: Path) -> set[str]:
    packages = {package_name}
    for init_file in source_root.rglob("__init__.py"):
        relative = init_file.parent.relative_to(source_root)
        if relative.parts:
            packages.add(f"{package_name}.{'.'.join(relative.parts)}")
    return packages


def _qualified_source(
    package_name: str, source_root: Path, qualified_name: str
) -> tuple[Path, str]:
    module_name, separator, attribute = qualified_name.partition(":")
    assert separator and attribute, f"invalid qualified plugin: {qualified_name}"
    assert module_name == package_name or module_name.startswith(f"{package_name}."), (
        f"{qualified_name}: source module must belong to {package_name}"
    )
    relative_name = module_name.removeprefix(package_name).lstrip(".")
    relative = Path(*relative_name.split(".")) if relative_name else Path()
    for candidate in (source_root / f"{relative}.py", source_root / relative / "__init__.py"):
        if candidate.is_file():
            return candidate, attribute
    raise AssertionError(f"{qualified_name}: source module does not belong to {source_root}")


def _assert_entry_points(
    owner: Path, manifest: dict[str, Any], package_name: str, source: Path
) -> None:
    entry_points = manifest["project"].get("entry-points", {})
    plugin_entry_points = entry_points.get("stackemic.plugins", {})
    assert isinstance(plugin_entry_points, dict) and len(plugin_entry_points) == 1
    entry_name, target = next(iter(plugin_entry_points.items()))
    assert entry_name == owner.name
    entry_source, attribute = _qualified_source(package_name, source, target)
    tree = ast.parse(entry_source.read_text(encoding="utf-8"), filename=str(entry_source))
    exported = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
    }
    exported.update(
        alias.asname or alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name != "*"
    )
    assert attribute in exported, f"{target}: exported symbol is missing"


def test_every_plugin_distribution_owns_flat_source_root() -> None:
    manifests = _manifests()
    assert len(manifests) == 11
    for manifest_path in manifests:
        owner = manifest_path.parent
        manifest = _load_manifest(manifest_path)
        package_name, source_root = _source_root(owner, manifest)
        setuptools = _setuptools_config(manifest, owner)
        packages = setuptools.get("packages")
        assert isinstance(packages, list), f"{owner}: explicit setuptools package list required"
        assert set(packages) == _expected_packages(package_name, source_root), (
            f"{owner}: package list does not describe flat src ownership"
        )
        package_data = setuptools.get("package-data", {})
        assert package_data.get(package_name) == ["py.typed"]
        _assert_entry_points(owner, manifest, package_name, source_root)


def test_flat_plugin_mapping_rejects_redundant_nested_root(tmp_path: Path) -> None:
    owner = tmp_path / "fake"
    source_root = owner / "src"
    (source_root / "stackemic" / "plugins" / "fake").mkdir(parents=True)
    manifest = {
        "tool": {
            "setuptools": {
                "package-dir": {"stackemic.plugins.fake": "src"},
            }
        }
    }
    with pytest.raises(AssertionError, match="redundant nested"):
        _source_root(owner, manifest)


def test_plugin_manifest_does_not_publish_undeclared_source_files() -> None:
    for manifest_path in _manifests():
        owner = manifest_path.parent
        manifest = _load_manifest(manifest_path)
        package_name, source_root = _source_root(owner, manifest)
        packages = set(_setuptools_config(manifest, owner)["packages"])
        python_package_dirs = {
            f"{package_name}.{'.'.join(path.parent.relative_to(source_root).parts)}"
            for path in source_root.rglob("__init__.py")
            if path.parent.relative_to(source_root).parts
        }
        assert package_name in packages
        assert python_package_dirs <= packages
