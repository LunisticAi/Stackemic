from __future__ import annotations

import ast
import json
import re
import tomllib
from pathlib import Path
from typing import Any

import pytest
from stackemic import __version__
from stackemic.adapters.sdk import Adapter

from tools.optional_test_requirements import require_or_skip

ROOT = Path(__file__).resolve().parents[4]
ADAPTERS_ROOT = ROOT / "packages" / "adapters"
ALLOWED_PROFILES = {"transport", "client-adapter", "vector-provider", "peer-transport"}
BASE_CLIENT_PACKAGE = ROOT / "packages" / "clients" / "typescript" / "package.json"
CLIENT_PLUGIN_ROOT = ROOT / "packages" / "clients" / "plugins"
GENERIC_IMPLEMENTATION_ROOTS = (
    ROOT / "packages" / "clients" / "typescript" / "src",
    ROOT / "packages" / "stackemic" / "src" / "stackemic" / "adapters" / "sdk",
    ROOT / "packages" / "stackemic" / "src" / "stackemic" / "plugins" / "sdk",
    ROOT / "packages" / "stackemic" / "src" / "stackemic" / "runtime" / "codegen",
)
SOURCE_SUFFIXES = {".cjs", ".js", ".mjs", ".ts", ".tsx"}
CONCRETE_CLIENT_PLUGIN_NAMES = ("tanstack", "webmcp")
OBSOLETE_ROLE_FILES = {
    "mapping.py",
    "server.py",
    "bundle.py",
    "routes.py",
    "app.py",
    "typer_app.py",
    "devtools.py",
    "rendering.py",
}
FORBIDDEN_ROOT_EXPORT_PREFIXES = (
    "build_",
    "register_",
    "map_",
    "render_",
    "invoke_",
)
APPROVED_ROOT_EXPORTS = {
    "cli": {
        "TyperAdapter",
        "CliCommandResult",
        "CliInvocationError",
        "current_cli_workspace",
    },
    "fastapi": {"FastAPIAdapter", "install_metrics"},
    "fastmcp": {
        "FastMCPAdapter",
        "MCPToolContentPolicy",
        "MCPIngestPlugin",
        "MCPInvocationError",
        "MCPNameWarning",
        "MCPSessionState",
        "OAuthIssuer",
    },
    "lancedb": {"LanceDB"},
    "sqlite_vectors": {"SQLiteVectors"},
    "starlette": {"StarletteAdapter"},
    "swagger": {"SwaggerAdapter"},
    "webmcp": {"WebMCPAdapter", "WebMCPSurface"},
}


def _manifests() -> tuple[Path, ...]:
    return tuple(sorted(ADAPTERS_ROOT.glob("*/pyproject.toml")))


def _load_manifest(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _extension(manifest: dict[str, Any], path: Path) -> dict[str, Any]:
    try:
        extension = manifest["tool"]["stackemic"]["extension"]
    except KeyError as exc:
        raise AssertionError(f"{path}: missing tool.stackemic.extension") from exc
    assert isinstance(extension, dict), f"{path}: extension must be a table"
    return extension


def _setuptools_config(manifest: dict[str, Any], owner: Path) -> dict[str, Any]:
    setuptools = manifest.get("tool", {}).get("setuptools", {})
    assert isinstance(setuptools, dict), f"{owner}: missing setuptools configuration"
    return setuptools


def _source_root(owner: Path, manifest: dict[str, Any], extension_id: str) -> Path:
    package_name = f"stackemic.adapters.{extension_id}"
    package_dir = _setuptools_config(manifest, owner).get("package-dir")
    assert isinstance(package_dir, dict), f"{owner}: missing explicit package-dir mapping"
    assert package_dir == {package_name: "src"}, (
        f"{owner}: adapter package-dir must map only {package_name!r} to src"
    )
    source_root = owner / "src"
    assert source_root.is_dir(), f"{owner}: missing src root"
    assert not (source_root / "stackemic").exists(), (
        f"{owner}: redundant nested stackemic source tree under src"
    )
    return source_root


def _qualified_source(
    owner: Path, manifest: dict[str, Any], extension_id: str, qualified_name: str
) -> tuple[Path, str]:
    module_name, separator, attribute = qualified_name.partition(":")
    assert separator and attribute, f"invalid qualified plugin: {qualified_name}"
    package_name = f"stackemic.adapters.{extension_id}"
    assert module_name == package_name or module_name.startswith(f"{package_name}."), (
        f"{qualified_name}: source module must belong to {package_name}"
    )
    source_root = _source_root(owner, manifest, extension_id)
    relative_name = module_name.removeprefix(package_name).lstrip(".")
    relative = Path(*relative_name.split(".")) if relative_name else Path()
    candidates = (source_root / f"{relative}.py", source_root / relative / "__init__.py")
    for candidate in candidates:
        if candidate.is_file():
            return candidate, attribute
    raise AssertionError(f"{qualified_name}: source module does not belong to {owner}")


def _literal_all(path: Path) -> tuple[str, ...]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "__all__" for target in statement.targets
        ):
            value = ast.literal_eval(statement.value)
            assert isinstance(value, (list, tuple)) and all(
                isinstance(item, str) for item in value
            ), f"{path}: __all__ must be a string sequence"
            return tuple(value)
    raise AssertionError(f"{path}: missing __all__")


def _imported_modules(
    tree: ast.AST,
    *,
    path: Path | None = None,
    source_root: Path | None = None,
    package_name: str | None = None,
) -> tuple[str, ...]:
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module == "__future__":
                continue
            if node.level:
                names.extend(
                    _relative_import_modules(
                        node,
                        path=path,
                        source_root=source_root,
                        package_name=package_name,
                    )
                )
                continue
            if node.module:
                names.append(node.module)
                if node.module in {"stackemic", "stackemic.adapters"}:
                    names.extend(
                        f"{node.module}.{alias.name}" for alias in node.names if alias.name != "*"
                    )
    return tuple(names)


def _relative_import_modules(
    node: ast.ImportFrom,
    *,
    path: Path | None = None,
    source_root: Path | None = None,
    package_name: str | None = None,
) -> tuple[str, ...]:
    if path is None or source_root is None or package_name is None:
        return (node.module,) if node.module else ()
    relative = path.relative_to(source_root)
    package_parts = [*package_name.split("."), *relative.parts[:-1]]
    base_length = len(package_parts) - node.level + 1
    if base_length < 0:
        return ()
    base = package_parts[:base_length]
    if node.module:
        return (".".join((*base, *node.module.split("."))),)
    return tuple(".".join((*base, alias.name)) for alias in node.names if alias.name != "*")


def _only_reexports_from_sdk_or_runtime(path: Path) -> bool:
    if path.name == "__init__.py":
        return False
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    nodes = []
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue
        nodes.append(node)
    if not nodes or not all(
        isinstance(node, (ast.Import, ast.ImportFrom, ast.Assign)) for node in nodes
    ):
        return False
    imports = _imported_modules(tree)
    if not imports or not all(
        module.startswith("stackemic.adapters.sdk") or module.startswith("stackemic.runtime")
        for module in imports
    ):
        return False
    return all(
        not isinstance(node, ast.Assign)
        or all(isinstance(target, ast.Name) and target.id == "__all__" for target in node.targets)
        for node in nodes
    )


def _exported_paths(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,) if value.startswith("./") else ()
    if isinstance(value, dict):
        paths: list[str] = []
        for child in value.values():
            paths.extend(_exported_paths(child))
        return tuple(paths)
    return ()


def _assert_built_exports(package_root: Path) -> None:
    package_json_path = package_root / "package.json"
    package = json.loads(package_json_path.read_text(encoding="utf-8"))
    for export_path in _exported_paths(package.get("exports", {})):
        assert (package_root / export_path[2:]).is_file(), (
            f"{package_json_path}: public export is not built: {export_path}"
        )


def _assert_client_package(owner: Path, relative: object) -> None:
    assert isinstance(relative, str) and relative.strip(), f"{owner}: invalid client package path"
    package_root = (owner / relative).resolve()
    assert not Path(relative).is_absolute(), f"{owner}: client package path must be relative"
    assert package_root.is_relative_to(owner.resolve()), f"{owner}: client package escapes owner"
    package_json_path = package_root / "package.json"
    assert package_json_path.is_file(), f"{owner}: missing {package_json_path}"
    package = json.loads(package_json_path.read_text(encoding="utf-8"))
    assert isinstance(package.get("name"), str) and package["name"], package_json_path
    assert isinstance(package.get("version"), str) and package["version"], package_json_path
    base_package = json.loads(BASE_CLIENT_PACKAGE.read_text(encoding="utf-8"))
    base_name = base_package["name"]
    base_version = base_package["version"]
    peer_dependencies = package.get("peerDependencies", {})
    assert (
        isinstance(peer_dependencies, dict) and peer_dependencies.get(base_name) == base_version
    ), f"{package_json_path}: SDK peer {base_name!r} must be {base_version!r}"
    public_imports = {
        base_name if export == "." else f"{base_name}{export[1:]}"
        for export in tuple(base_package.get("exports", {}))
    }
    source_root = package_root / "src"
    if source_root.is_dir():
        for source in source_root.rglob("*"):
            if source.suffix not in SOURCE_SUFFIXES or not source.is_file():
                continue
            source_text = source.read_text(encoding="utf-8")
            for imported in re.findall(
                rf"[\"']({re.escape(base_name)}(?:/[^\"']*)?)[\"']", source_text
            ):
                assert imported in public_imports, f"{source}: non-public SDK import {imported!r}"
            for imported in re.findall(
                r"(?:from\s+|import\s*(?:\(\s*)?|require\s*\(\s*)[\"'](\.{1,2}/[^\"']+)[\"']",
                source_text,
            ):
                resolved = (source.parent / imported).resolve()
                assert resolved.is_relative_to(package_root.resolve()), (
                    f"{source}: relative source import escapes client package: {imported!r}"
                )


def _independent_client_package_roots() -> tuple[Path, ...]:
    direct_packages = [
        package_json.parent for package_json in CLIENT_PLUGIN_ROOT.glob("*/package.json")
    ]
    grouped_packages = [
        package_json.parent
        for group in CLIENT_PLUGIN_ROOT.glob("*/")
        for package_json in group.glob("*/package.json")
    ]
    return tuple(sorted(set(direct_packages + grouped_packages)))


def _assert_profile_entry_points(
    owner: Path, manifest: dict[str, Any], extension: dict[str, Any]
) -> None:
    entry_points = manifest["project"].get("entry-points", {})
    adapter_entry_points = entry_points.get("stackemic.adapters", {})
    if extension["profile"] not in {"transport", "client-adapter"}:
        assert "stackemic.adapters" not in entry_points, (
            f"{owner}: non-transport profile publishes stackemic.adapters entry points"
        )
        return
    assert isinstance(adapter_entry_points, dict) and len(adapter_entry_points) == 1
    entry_point = next(iter(adapter_entry_points.items()))
    assert entry_point[0] == extension["id"]
    expected_prefix = f"stackemic.adapters.{extension['id']}.adapter:"
    assert entry_point[1].startswith(expected_prefix)
    source, attribute = _qualified_source(owner, manifest, extension["id"], entry_point[1])
    tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
    adapter_nodes = [
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == attribute
    ]
    assert len(adapter_nodes) == 1, f"{entry_point[1]}: adapter class is missing"
    adapter_class = adapter_nodes[0]
    assert any(
        isinstance(base, ast.Name) and base.id == Adapter.__name__ for base in adapter_class.bases
    ), f"{entry_point[1]}: adapter must inherit {Adapter.__name__}"
    methods = {
        node.name
        for node in adapter_class.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    allowed = {
        "__init__",
        "build",
        "prepare_refresh",
        "prepare_response",
        "serve_merged",
        "server_names",
    }
    assert methods <= allowed, f"{adapter_class}: unexpected adapter methods {sorted(methods)}"


def _assert_transport_role_packages(source_root: Path) -> None:
    projection_roles = (
        (source_root / "projection.py").is_file(),
        (source_root / "projection" / "__init__.py").is_file(),
    )
    runtime_roles = (
        (source_root / "runtime.py").is_file(),
        (source_root / "runtime" / "__init__.py").is_file(),
    )
    assert sum(projection_roles) <= 1, f"{source_root}: projection role is not unique"
    if (source_root / "projection").is_dir():
        assert projection_roles[1], f"{source_root}: projection role package is missing __init__.py"
    assert sum(projection_roles) == 1 or (source_root / "documentation.py").is_file(), (
        f"{source_root}: projection or documentation role is required"
    )
    assert sum(runtime_roles) == 1, f"{source_root}: runtime role is not unique"


def _assert_transport_source_boundaries(source_root: Path, extension_id: str) -> None:
    package_name = f"stackemic.adapters.{extension_id}"
    for path in source_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for imported in _imported_modules(
            tree,
            path=path,
            source_root=source_root,
            package_name=package_name,
        ):
            if imported.startswith("stackemic.adapters."):
                parts = imported.split(".")
                assert len(parts) < 3 or parts[2] in {"sdk", extension_id}, (
                    f"{path}: cross-adapter import {imported}"
                )
            if imported == "stackemic.runtime" or imported.startswith("stackemic.runtime."):
                # The installed launcher, its target resolver, and the saved target of the
                # resolver join the runtime service.
                assert path.name in {"launcher.py", "resolve.py", "saved_target.py"} and (
                    imported == "stackemic.runtime.application_service"
                ), f"{path}: runtime import {imported}"
        assert not _only_reexports_from_sdk_or_runtime(path), (
            f"{path}: compatibility-only forwarding module"
        )


def _assert_generic_implementation_has_no_concrete_plugins(
    roots: tuple[Path, ...],
) -> None:
    for root in roots:
        assert root.exists(), root
        paths = (root,) if root.is_file() else root.rglob("*")
        for path in paths:
            if not path.is_file() or path.suffix not in {".py", ".ts", ".tsx"}:
                continue
            source = path.read_text(encoding="utf-8").lower()
            if path == ROOT / "packages/stackemic/src/stackemic/adapters/sdk/documentation.py":
                # The SDK owns the wire kind, not a dependency on the adapter package.
                source = source.replace('"webmcp.tool"', '"adapter.tool"')
            for plugin_name in CONCRETE_CLIENT_PLUGIN_NAMES:
                assert plugin_name not in source, (
                    f"{path}: generic implementation references {plugin_name}"
                )


def test_every_adapter_owner_declares_one_valid_profile() -> None:
    manifests = _manifests()
    assert manifests
    ids: set[str] = set()
    for manifest_path in manifests:
        owner = manifest_path.parent
        manifest = _load_manifest(manifest_path)
        extension = _extension(manifest, manifest_path)
        extension_id = extension.get("id")
        profile = extension.get("profile")
        assert extension_id == owner.name
        assert extension_id not in ids
        assert profile in ALLOWED_PROFILES
        assert isinstance(extension.get("python-plugins"), list)
        assert isinstance(extension.get("client-packages"), list)
        ids.add(extension_id)

        for plugin in extension["python-plugins"]:
            source, attribute = _qualified_source(owner, manifest, extension_id, plugin)
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
            assert any(
                isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name == attribute
                for node in tree.body
            ), f"{plugin}: exported symbol is missing"
        for package in extension["client-packages"]:
            _assert_client_package(owner, package)
        _assert_profile_entry_points(owner, manifest, extension)


def test_transport_profiles_obey_canonical_adapter_grammar() -> None:
    for manifest_path in _manifests():
        owner = manifest_path.parent
        manifest = _load_manifest(manifest_path)
        extension = _extension(manifest, manifest_path)
        if extension["profile"] != "transport":
            continue
        extension_id = extension["id"]
        source_root = _source_root(owner, manifest, extension_id)
        assert (source_root / "adapter.py").is_file(), source_root
        _assert_transport_role_packages(source_root)
        _assert_profile_entry_points(owner, manifest, extension)
        _assert_transport_source_boundaries(source_root, extension_id)

        for filename in OBSOLETE_ROLE_FILES:
            assert not (source_root / filename).exists(), f"{source_root / filename} is obsolete"
        package_data = manifest.get("tool", {}).get("setuptools", {}).get("package-data", {})
        package_data_text = json.dumps(package_data)
        assert (source_root / "py.typed").is_file()
        assert "py.typed" in package_data_text

        exports = _literal_all(source_root / "__init__.py")
        assert set(exports) == APPROVED_ROOT_EXPORTS[extension_id]
        assert not any(export.startswith(FORBIDDEN_ROOT_EXPORT_PREFIXES) for export in exports)


def test_webmcp_python_and_npm_owners_match_artifact_contract() -> None:
    manifest_path = ADAPTERS_ROOT / "webmcp" / "pyproject.toml"
    manifest = _load_manifest(manifest_path)
    extension = _extension(manifest, manifest_path)
    assert extension["id"] == "webmcp"
    assert extension["artifact-version"] == 3
    package_root = ADAPTERS_ROOT / "webmcp" / "client" / "typescript"
    package = json.loads((package_root / "package.json").read_text(encoding="utf-8"))
    assert package["stackemic"]["ownerId"] == extension["id"]
    assert package["stackemic"]["artifactVersion"] == extension["artifact-version"]


def test_independent_client_packages_obey_the_linked_client_contract() -> None:
    independent_packages = _independent_client_package_roots()
    assert independent_packages
    for package_root in independent_packages:
        _assert_client_package(package_root, ".")


def test_linked_client_public_exports_have_built_javascript_and_declarations() -> None:
    package_roots = [
        manifest_path.parent / package
        for manifest_path in _manifests()
        for package in _extension(_load_manifest(manifest_path), manifest_path)["client-packages"]
    ]
    package_roots.extend(_independent_client_package_roots())
    unbuilt = [root for root in package_roots if not (root / "dist").is_dir()]
    if unbuilt:
        require_or_skip(
            f"{unbuilt[0]} is not built: "
            "run `make ensure-typescript-install ensure-typescript-build`"
        )
    for package_root in package_roots:
        _assert_built_exports(package_root)


def test_generic_sdk_and_generation_have_no_concrete_plugin_names() -> None:
    _assert_generic_implementation_has_no_concrete_plugins(GENERIC_IMPLEMENTATION_ROOTS)


def test_adapter_manifests_explicitly_map_flat_source_roots() -> None:
    for manifest_path in _manifests():
        owner = manifest_path.parent
        manifest = _load_manifest(manifest_path)
        extension = _extension(manifest, manifest_path)
        extension_id = extension["id"]
        package_name = f"stackemic.adapters.{extension_id}"
        source_root = _source_root(owner, manifest, extension_id)
        packages = _setuptools_config(manifest, owner).get("packages")
        assert isinstance(packages, list), f"{owner}: explicit setuptools package list required"
        expected_packages = {package_name}
        for init_file in source_root.rglob("__init__.py"):
            relative = init_file.parent.relative_to(source_root)
            if relative.parts:
                expected_packages.add(f"{package_name}.{'.'.join(relative.parts)}")
        assert set(packages) == expected_packages, (
            f"{owner}: package list does not describe flat src ownership"
        )


def test_flat_source_mapping_rejects_redundant_nested_root(tmp_path: Path) -> None:
    owner = tmp_path / "fake"
    source_root = owner / "src"
    (source_root / "stackemic" / "adapters" / "fake").mkdir(parents=True)
    manifest = {
        "tool": {
            "setuptools": {
                "package-dir": {"stackemic.adapters.fake": "src"},
            }
        }
    }
    with pytest.raises(AssertionError, match="redundant nested"):
        _source_root(owner, manifest, "fake")


def _write_client_fixture(
    owner: Path,
    *,
    package_name: str,
    sdk_peer: str,
    source: str | None = None,
) -> None:
    package_root = owner / "client"
    (package_root / "dist").mkdir(parents=True)
    (package_root / "dist" / "index.js").write_text("", encoding="utf-8")
    (package_root / "dist" / "index.d.ts").write_text("", encoding="utf-8")
    (package_root / "package.json").write_text(
        json.dumps(
            {
                "name": package_name,
                "version": __version__,
                "peerDependencies": {"@lunisticai/stackemic": sdk_peer},
                "exports": {
                    ".": {
                        "import": "./dist/index.js",
                        "types": "./dist/index.d.ts",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    if source is not None:
        (package_root / "src").mkdir()
        (package_root / "src" / "index.ts").write_text(source, encoding="utf-8")


@pytest.mark.parametrize(
    "package_name", ["@lunisticai/stackemic-webmcp", "@lunisticai/stackemic-tanstack"]
)
def test_linked_client_peer_guard_rejects_wrong_sdk_for_independent_owners(
    tmp_path: Path, package_name: str
) -> None:
    _write_client_fixture(
        tmp_path / package_name.rsplit("/", 1)[1],
        package_name=package_name,
        sdk_peer="9.9.9",
    )
    with pytest.raises(AssertionError, match="SDK peer"):
        _assert_client_package(
            tmp_path / package_name.rsplit("/", 1)[1],
            "client",
        )


@pytest.mark.parametrize(
    "package_name", ["@lunisticai/stackemic-webmcp", "@lunisticai/stackemic-tanstack"]
)
def test_linked_client_public_import_guard_rejects_base_private_modules(
    tmp_path: Path, package_name: str
) -> None:
    owner = tmp_path / package_name.rsplit("/", 1)[1]
    _write_client_fixture(
        owner,
        package_name=package_name,
        sdk_peer=__version__,
        source="import { value } from '@lunisticai/stackemic/src/private';\n",
    )
    with pytest.raises(AssertionError, match="non-public SDK import"):
        _assert_client_package(owner, "client")


def test_linked_client_guard_rejects_relative_base_client_import(tmp_path: Path) -> None:
    owner = tmp_path / "relative-base-import"
    _write_client_fixture(
        owner,
        package_name="@lunisticai/stackemic-tanstack",
        sdk_peer=__version__,
        source="import { bundle } from '../../../../clients/typescript/src/bundle';\n",
    )
    with pytest.raises(AssertionError, match="relative source import"):
        _assert_client_package(owner, "client")


def test_non_transport_profile_guard_rejects_adapter_entry_point_fixture() -> None:
    manifest = {
        "project": {
            "entry-points": {"stackemic.adapters": {"webmcp": "stackemic.adapters.webmcp:Plugin"}}
        }
    }
    with pytest.raises(AssertionError, match="non-transport"):
        _assert_profile_entry_points(
            Path("webmcp"), manifest, {"id": "webmcp", "profile": "vector-provider"}
        )


def test_transport_role_guard_accepts_documentation_without_route_projection(
    tmp_path: Path,
) -> None:
    (tmp_path / "documentation.py").write_text("", encoding="utf-8")
    (tmp_path / "runtime.py").write_text("", encoding="utf-8")
    _assert_transport_role_packages(tmp_path)


def test_transport_role_guard_rejects_duplicate_projection_with_documentation(
    tmp_path: Path,
) -> None:
    for module in ("documentation", "runtime", "projection"):
        (tmp_path / f"{module}.py").write_text("", encoding="utf-8")
    (tmp_path / "projection").mkdir()
    (tmp_path / "projection/__init__.py").write_text("", encoding="utf-8")
    with pytest.raises(AssertionError, match="projection role is not unique"):
        _assert_transport_role_packages(tmp_path)


@pytest.mark.parametrize("role", ["projection", "runtime"])
def test_transport_role_guard_rejects_bare_role_directories(tmp_path: Path, role: str) -> None:
    source_root = tmp_path / "stackemic" / "adapters" / "fake"
    source_root.mkdir(parents=True)
    for other_role in {"projection", "runtime"} - {role}:
        (source_root / f"{other_role}.py").write_text("", encoding="utf-8")
    (source_root / role).mkdir()
    with pytest.raises(AssertionError, match=f"{role} role"):
        _assert_transport_role_packages(source_root)


@pytest.mark.parametrize(
    ("filename", "source", "message"),
    [
        (
            "absolute.py",
            "from stackemic.adapters import starlette\n",
            "cross-adapter import .*starlette",
        ),
        (
            "relative.py",
            "from ..starlette import StarletteAdapter\n",
            "cross-adapter import .*starlette",
        ),
        (
            "runtime.py",
            "from ...runtime.boot.app import assembly\n",
            "runtime import .*runtime",
        ),
        (
            "stackemic-runtime.py",
            "from stackemic import runtime\n",
            "runtime import .*runtime",
        ),
    ],
)
def test_python_import_guard_rejects_cross_adapter_fixture(
    tmp_path: Path, filename: str, source: str, message: str
) -> None:
    source_root = tmp_path / "stackemic" / "adapters" / "fastapi"
    source_root.mkdir(parents=True)
    path = source_root / filename
    path.write_text(source, encoding="utf-8")
    with pytest.raises(AssertionError, match=message):
        _assert_transport_source_boundaries(source_root, "fastapi")


def test_forwarding_guard_rejects_future_annotated_fixture(tmp_path: Path) -> None:
    source_root = tmp_path / "stackemic" / "adapters" / "fastapi"
    source_root.mkdir(parents=True)
    path = source_root / "forwarding.py"
    path.write_text(
        "from __future__ import annotations\n"
        "from stackemic.adapters.sdk import Adapter\n"
        "__all__ = ['Adapter']\n",
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="compatibility-only forwarding"):
        _assert_transport_source_boundaries(source_root, "fastapi")


@pytest.mark.parametrize(
    ("filename", "source"),
    [
        ("webmcp.ts", "export const plugin = 'webmcp';\n"),
        ("tanstack.py", "PLUGIN = 'tanstack'\n"),
        ("documentation.py", 'KIND = "webmcp.tool"\n'),
    ],
)
def test_generic_guard_rejects_concrete_plugin_fixture(
    tmp_path: Path, filename: str, source: str
) -> None:
    path = tmp_path / filename
    path.write_text(source, encoding="utf-8")
    with pytest.raises(AssertionError, match="generic implementation"):
        _assert_generic_implementation_has_no_concrete_plugins((tmp_path,))
