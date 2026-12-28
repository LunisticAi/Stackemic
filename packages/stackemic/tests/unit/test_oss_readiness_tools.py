from __future__ import annotations

import importlib.util
import io
import os
import re
import subprocess
import tarfile
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[4]


def _load_tool(name: str) -> ModuleType:
    path = ROOT / "tools" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise AssertionError(f"unable to load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _valid_project_metadata() -> dict[str, object]:
    return {
        "name": "stackemic-example",
        "version": "0.1.0",
        "description": "Example Stackemic package",
        "readme": "README.md",
        "requires-python": ">=3.11",
        "authors": [{"name": "Stackemic Team"}],
        "license": "MPL-2.0",
        "license-files": ["LICENSE"],
        "classifiers": [
            "Programming Language :: Python :: 3",
            "Programming Language :: Python :: 3.11",
            "Programming Language :: Python :: 3.12",
            "Programming Language :: Python :: 3.13",
            "Programming Language :: Python :: 3.14",
        ],
        "keywords": ["stackemic", "example"],
        "urls": {
            "Homepage": "https://github.com/LunisticAi/Stackemic",
            "Documentation": "https://github.com/LunisticAi/Stackemic/tree/main/docs",
            "Repository": "https://github.com/LunisticAi/Stackemic",
            "Changelog": "https://github.com/LunisticAi/Stackemic/blob/main/CHANGELOG.md",
            "Issues": "https://github.com/LunisticAi/Stackemic/issues",
        },
    }


def _write_metadata_wheel(
    path: Path,
    *,
    name: str,
    payload: tuple[str, ...] = (),
) -> None:
    normalized = name.replace("-", "_")
    dist_info = f"{normalized}-0.3.0.dist-info"
    metadata = (
        f"Metadata-Version: 2.4\nName: {name}\nVersion: 0.3.0\n"
        "License-Expression: MPL-2.0\nLicense-File: LICENSE\n"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{dist_info}/METADATA", metadata)
        archive.writestr(f"{dist_info}/licenses/LICENSE", b"license")
        for member in payload:
            archive.writestr(member, b"code")


def test_release_wheel_checks_distinguish_core_and_installation_metadata(
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    core = tmp_path / "stackemic_core-0.3.0-py3-none-any.whl"
    _write_metadata_wheel(
        core,
        name="stackemic-core",
        payload=(
            "stackemic/tooling/migrations/__init__.py",
            "stackemic/tooling/migrations/upgrade.py",
            "stackemic/databases/migrations/__init__.py",
            "stackemic/databases/migrations/environment/env.py",
            "stackemic/databases/migrations/environment/script.py.mako",
            "stackemic/databases/migrations/framework/jobs_0001_durable_jobs.py",
            "stackemic/databases/migrations/framework/jobs_0002_requirements.py",
            "stackemic/databases/migrations/framework/mesh_0001_node_network.py",
            "stackemic/databases/migrations/framework/mesh_0002_invite_application.py",
            "stackemic/databases/migrations/framework/mesh_0003_change_lanes.py",
            "stackemic/databases/migrations/framework/mesh_0004_access_grants.py",
            "stackemic/databases/migrations/framework/mesh_0005_job_moves.py",
            "stackemic/databases/migrations/framework/mesh_0006_light_members.py",
            "stackemic/databases/migrations/framework/hotswap_0001_metadata.py",
        ),
    )
    installation = tmp_path / "stackemic-0.3.0-py3-none-any.whl"
    _write_metadata_wheel(installation, name="stackemic")
    invalid_installation = tmp_path / "stackemic-invalid.whl"
    _write_metadata_wheel(
        invalid_installation,
        name="stackemic",
        payload=("stackemic/__init__.py",),
    )

    assert tool._check_wheel(core, b"license") == []
    assert tool._check_wheel(installation, b"license") == []
    assert "must not contain Python code" in "\n".join(
        tool._check_wheel(invalid_installation, b"license")
    )


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("authors", [{}], "project.authors entries require a name"),
        (
            "license",
            {"text": "MPL-2.0"},
            "project.license must use the SPDX string MPL-2.0",
        ),
        ("keywords", [], "project.keywords is required"),
        ("readme", "", "project.readme is required"),
        (
            "license-files",
            [],
            "project.license-files must contain only LICENSE",
        ),
    ],
)
def test_release_metadata_rejects_incomplete_public_metadata(
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: object,
    expected: str,
) -> None:
    tool = _load_tool("check_release_packages")
    project = _valid_project_metadata()
    project[field] = value
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": project,
        },
    )

    assert any(expected in error for error in tool._check_metadata(Path("packages/example")))


def test_release_metadata_rejects_empty_project_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = _load_tool("check_release_packages")
    project = _valid_project_metadata()
    project["urls"] = {**project["urls"], "Issues": " "}
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": project,
        },
    )

    assert (
        "packages/example: project.urls.Issues must be a valid HTTPS URL"
        in tool._check_metadata(Path("packages/example"))
    )


def test_release_metadata_rejects_partial_python_support_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = _load_tool("check_release_packages")
    project = _valid_project_metadata()
    project["classifiers"] = [
        classifier
        for classifier in project["classifiers"]
        if classifier != "Programming Language :: Python :: 3.14"
    ]
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": project,
        },
    )

    assert (
        "packages/example: Python classifiers must be exactly "
        "3.11, 3.12, 3.13, 3.14" in tool._check_metadata(Path("packages/example"))
    )


def test_release_metadata_rejects_url_without_a_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = _load_tool("check_release_packages")
    project = _valid_project_metadata()
    project["urls"] = {**project["urls"], "Issues": "https://"}
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": project,
        },
    )

    assert (
        "packages/example: project.urls.Issues must be a valid HTTPS URL"
        in tool._check_metadata(Path("packages/example"))
    )


def test_release_metadata_rejects_noncanonical_repository_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = _load_tool("check_release_packages")
    project = _valid_project_metadata()
    project["urls"] = {
        **project["urls"],
        "Repository": "https://example.com/stackemic",
    }
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": project,
        },
    )

    assert (
        "packages/example: project.urls.Repository must be "
        "https://github.com/LunisticAi/Stackemic" in tool._check_metadata(Path("packages/example"))
    )


def test_release_metadata_rejects_deprecated_license_classifier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = _load_tool("check_release_packages")
    project = _valid_project_metadata()
    project["classifiers"] = [
        *project["classifiers"],
        "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)",
    ]
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": project,
        },
    )

    assert (
        "packages/example: project.classifiers must not include deprecated "
        "license classifiers" in tool._check_metadata(Path("packages/example"))
    )


@pytest.mark.parametrize(
    "requirement",
    [
        "example==1.0",
        "example>=1.0",
        "example<2.0",
        "example~=1.0",
        "example @ https://example.com/example-1.0.tar.gz",
    ],
)
def test_release_metadata_rejects_unbounded_publish_requirements(
    monkeypatch: pytest.MonkeyPatch,
    requirement: str,
) -> None:
    tool = _load_tool("check_release_packages")
    project = _valid_project_metadata()
    project["dependencies"] = [requirement]
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": project,
        },
    )

    assert any(
        "project.dependencies requirement must use a bounded >= and < range" in error
        for error in tool._check_metadata(Path("packages/example"))
    )


def test_release_metadata_validates_optional_publish_requirements(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = _load_tool("check_release_packages")
    project = _valid_project_metadata()
    project["optional-dependencies"] = {"redis": ["redis>=5"]}
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": project,
        },
    )

    assert any(
        "project.optional-dependencies.redis requirement must use a bounded >= and < range" in error
        for error in tool._check_metadata(Path("packages/example"))
    )


def test_release_metadata_requires_pep_639_capable_setuptools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = _load_tool("check_release_packages")
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=64", "wheel"]},
            "project": _valid_project_metadata(),
        },
    )

    assert (
        "packages/example: build-system.requires must include setuptools>=77"
        in tool._check_metadata(Path("packages/example"))
    )


def test_release_metadata_requires_existing_readme(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": _valid_project_metadata(),
        },
    )

    assert (
        "packages/example: project.readme file does not exist: README.md"
        in tool._check_metadata(Path("packages/example"))
    )


def test_release_metadata_rejects_readme_outside_package(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    project = _valid_project_metadata()
    project["readme"] = "../../README.md"
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": project,
        },
    )

    assert (
        "packages/example: project.readme must point to a file inside the package"
        in tool._check_metadata(Path("packages/example"))
    )


def test_release_metadata_rejects_license_text_drift(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    package_root = Path("packages/example")
    (tmp_path / package_root).mkdir(parents=True)
    (tmp_path / "LICENSE").write_text("canonical license\n", encoding="utf-8")
    (tmp_path / package_root / "LICENSE").write_text(
        "stale license\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": _valid_project_metadata(),
        },
    )

    assert "packages/example: LICENSE must match the repository LICENSE" in tool._check_metadata(
        package_root
    )


def test_release_metadata_accepts_complete_canonical_metadata(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    package_root = Path("packages/example")
    (tmp_path / package_root).mkdir(parents=True)
    (tmp_path / "LICENSE").write_text("canonical license\n", encoding="utf-8")
    (tmp_path / package_root / "LICENSE").write_text(
        "canonical license\n",
        encoding="utf-8",
    )
    (tmp_path / package_root / "README.md").write_text(
        "# Example\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(
        tool,
        "_load_pyproject",
        lambda _package_root: {
            "build-system": {"requires": ["setuptools>=77", "wheel"]},
            "project": _valid_project_metadata(),
        },
    )

    assert tool._check_metadata(package_root) == []


def _is_test_project(manifest: Path) -> bool:
    """Test fixtures and end-to-end probes are projects, not released packages."""
    return bool({"tests", "e2e", "fixtures"} & set(manifest.relative_to(ROOT).parts))


def test_release_package_roots_cover_every_python_distribution() -> None:
    tool = _load_tool("check_release_packages")
    # The native relay has its own release line (.github/workflows/relay-release.yml).
    own_release_lines = {Path("packages/adapters/fastmcp/relay")}
    discovered = {
        path.parent.relative_to(ROOT)
        for path in (ROOT / "packages").glob("**/pyproject.toml")
        if not _is_test_project(path)
    }

    assert set(tool.PACKAGE_ROOTS) == discovered - own_release_lines


def test_release_build_refuses_to_delete_repository_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = _load_tool("check_release_packages")
    monkeypatch.setattr(tool.shutil, "rmtree", lambda _path: None)
    monkeypatch.setattr(
        tool.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess([], 0),
    )

    with pytest.raises(ValueError, match="output directory"):
        tool.build_packages(ROOT)


def test_release_build_refuses_in_repo_output_outside_dist(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    repository = tmp_path / "repository"
    repository.mkdir()
    monkeypatch.setattr(tool, "ROOT", repository)

    with pytest.raises(ValueError, match="must be under"):
        tool.build_packages(repository / "build")


def test_release_build_accepts_coordinated_bundle_staging_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    repository = tmp_path / "repository"
    repository.mkdir()
    observed: list[Path] = []
    monkeypatch.setattr(tool, "ROOT", repository)
    monkeypatch.setattr(tool, "PACKAGE_ROOTS", [])
    monkeypatch.setattr(
        tool,
        "check_distribution_artifacts",
        lambda outdir, *, report_path=None: observed.append(outdir),
    )

    outdir = repository / "dist-release" / "python"
    tool.build_packages(outdir)

    assert observed == [outdir]
    assert outdir.is_dir()


def test_release_build_preserves_unrelated_external_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    repository = tmp_path / "repository"
    repository.mkdir()
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    sentinel = unrelated / "keep.txt"
    sentinel.write_text("keep\n", encoding="utf-8")
    monkeypatch.setattr(tool, "ROOT", repository)

    with pytest.raises(ValueError, match="external release output directory"):
        tool.build_packages(unrelated)

    assert sentinel.read_text(encoding="utf-8") == "keep\n"


def test_distribution_artifacts_require_canonical_license_content(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    license_text = b"canonical license\n"
    metadata = (
        b"Metadata-Version: 2.4\n"
        b"Name: example\n"
        b"Version: 1.0.0\n"
        b"License-Expression: MPL-2.0\n"
        b"License-File: LICENSE\n"
    )
    (tmp_path / "LICENSE").write_bytes(license_text)
    package_root = tmp_path / "packages/example"
    package_root.mkdir(parents=True)
    (package_root / "pyproject.toml").write_text(
        '[project]\nname = "example"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    outdir = tmp_path / "dist"
    outdir.mkdir()
    wheel = outdir / "example-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, mode="w") as archive:
        archive.writestr("example-1.0.0.dist-info/licenses/LICENSE", license_text)
        archive.writestr("example-1.0.0.dist-info/METADATA", metadata)
    sdist = outdir / "example-1.0.0.tar.gz"
    with tarfile.open(sdist, mode="w:gz") as archive:
        for name, content in (
            ("example-1.0.0/LICENSE", license_text),
            ("example-1.0.0/PKG-INFO", metadata),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "PACKAGE_ROOTS", [Path("packages/example")])

    tool.check_distribution_artifacts(outdir)

    with zipfile.ZipFile(wheel, mode="w") as archive:
        archive.writestr("example-1.0.0.dist-info/METADATA", metadata)
    with pytest.raises(RuntimeError, match="wheel must contain one packaged LICENSE"):
        tool.check_distribution_artifacts(outdir)


def test_release_build_cleanup_removes_only_validated_package_build_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    repository = tmp_path / "repository"
    package = repository / "packages/example"
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text("[project]\nname='example'\n")
    stale = package / "build/lib/stackemic/migrations/legacy.py"
    stale.parent.mkdir(parents=True)
    stale.write_text("legacy = True\n", encoding="utf-8")
    sentinel = package / "keep.txt"
    sentinel.write_text("keep\n", encoding="utf-8")
    monkeypatch.setattr(tool, "ROOT", repository)

    tool._clean_package_build_directory(Path("packages/example"))

    assert not (package / "build").exists()
    assert sentinel.read_text(encoding="utf-8") == "keep\n"


@pytest.mark.skipif(os.name == "nt", reason="symlink semantics are POSIX-specific")
def test_release_build_cleanup_rejects_symlinked_build_directory(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    repository = tmp_path / "repository"
    package = repository / "packages/example"
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text("[project]\nname='example'\n")
    external = tmp_path / "external"
    external.mkdir()
    sentinel = external / "keep.txt"
    sentinel.write_text("keep\n", encoding="utf-8")
    (package / "build").symlink_to(external, target_is_directory=True)
    monkeypatch.setattr(tool, "ROOT", repository)

    with pytest.raises(ValueError, match="unsafe package build directory"):
        tool._clean_package_build_directory(Path("packages/example"))

    assert sentinel.read_text(encoding="utf-8") == "keep\n"


def test_core_wheel_rejects_removed_migration_modules(
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_release_packages")
    wheel = tmp_path / "stackemic-1.0.0-py3-none-any.whl"
    metadata = "Name: stackemic-core\nLicense-Expression: MPL-2.0\nLicense-File: LICENSE\n"
    with zipfile.ZipFile(wheel, mode="w") as archive:
        archive.writestr("stackemic-1.0.0.dist-info/METADATA", metadata)
        archive.writestr("stackemic-1.0.0.dist-info/licenses/LICENSE", b"license")
        archive.writestr("stackemic/tooling/migrations/__init__.py", "")
        archive.writestr(
            "stackemic/tooling/migrations/lifecycle/service.py",
            "",
        )
        archive.writestr("stackemic/migrations/backend.py", "legacy = True")

    errors = tool._check_wheel(wheel, b"license")

    assert any("removed migration modules" in error for error in errors)


@pytest.mark.parametrize(
    "text",
    [
        "~~~python\nprint('open')\n",
        "   ```python\nprint('mismatched')\n   ~~~\n",
    ],
)
def test_markdown_fence_check_rejects_unbalanced_or_mismatched_fences(text: str) -> None:
    tool = _load_tool("check_oss_readiness")

    assert tool._check_markdown_fences(Path("README.md"), text) == [
        "README.md: unbalanced Markdown code fences"
    ]


@pytest.mark.parametrize(
    "text",
    [
        "```python\nprint('balanced')\n```\n",
        "~~~~\ncontent\n~~~~\n",
        "    ```\nindented code, not a fence\n",
    ],
)
def test_markdown_fence_check_accepts_balanced_or_indented_content(
    text: str,
) -> None:
    tool = _load_tool("check_oss_readiness")

    assert tool._check_markdown_fences(Path("README.md"), text) == []


@pytest.mark.parametrize(
    "text",
    [
        "Run `pytest stackemic/tests -q`.\n",
        "Source lives under `stackemic/src/stackemic`.\n",
        "Run `black src` before committing.\n",
    ],
)
def test_docs_check_rejects_stale_root_layout_references(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    text: str,
) -> None:
    tool = _load_tool("check_oss_readiness")
    path = Path("README.md")
    (tmp_path / path).write_text(text, encoding="utf-8")
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "PUBLIC_DOCS", [path])

    assert tool.check_docs() == [f"{path}: stale repository layout reference"]


def _write_js_package(
    root: Path,
    *,
    dependencies: dict[str, str],
    lock_dependencies: dict[str, str],
    lock_packages: dict[str, dict[str, object]] | None = None,
    lockfile_version: int = 3,
    node_engine: str = ">=24.18 <25",
    npm_engine: str = ">=11.5.1 <12",
) -> Path:
    package_root = Path("packages/example")
    full_root = root / package_root
    full_root.mkdir(parents=True)
    (full_root / "package.json").write_text(
        (
            '{"name":"example","version":"1.0.0","dependencies":'
            f"{_json_object(dependencies)}"
            f',"engines":{{"node":"{node_engine}","npm":"{npm_engine}"}}'
            "}"
        ),
        encoding="utf-8",
    )
    packages: dict[str, dict[str, object]] = {
        "": {
            "name": "example",
            "version": "1.0.0",
            "dependencies": lock_dependencies,
            "engines": {"node": node_engine, "npm": npm_engine},
        }
    }
    packages.update(lock_packages or {})
    (full_root / "package-lock.json").write_text(
        (
            '{"name":"example","version":"1.0.0",'
            f'"lockfileVersion":{lockfile_version},'
            f'"packages":{_json_object(packages)}'
            "}"
        ),
        encoding="utf-8",
    )
    return package_root


def _json_object(value: object) -> str:
    import json

    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def test_js_manifest_check_rejects_lock_dependency_drift(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_oss_readiness")
    package_root = _write_js_package(
        tmp_path,
        dependencies={"inside": "1.0.0"},
        lock_dependencies={"inside": "2.0.0"},
    )
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "JS_PACKAGES", [package_root])

    assert tool.check_js_manifests() == [
        "packages/example: lock root dependencies do not match package.json"
    ]


def test_js_package_roots_cover_every_javascript_package() -> None:
    tool = _load_tool("check_oss_readiness")
    discovered = {
        path.parent.relative_to(ROOT)
        for search_root in (ROOT / "packages", ROOT / "examples")
        for path in search_root.glob("**/package.json")
        if "node_modules" not in path.parts and not _is_test_project(path)
    }

    assert set(tool.JS_PACKAGES) == discovered


def test_js_manifest_check_rejects_legacy_lockfile_version(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_oss_readiness")
    package_root = _write_js_package(
        tmp_path,
        dependencies={},
        lock_dependencies={},
        lockfile_version=1,
    )
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "JS_PACKAGES", [package_root])

    assert tool.check_js_manifests() == [
        "packages/example: package-lock.json must use lockfileVersion 2 or newer"
    ]


def test_js_manifest_check_rejects_unsupported_node_engine(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_oss_readiness")
    package_root = _write_js_package(
        tmp_path,
        dependencies={},
        lock_dependencies={},
        node_engine=">=20",
    )
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "JS_PACKAGES", [package_root])

    assert tool.check_js_manifests() == ["packages/example: engines.node must be >=24.18 <25"]


def test_js_manifest_check_rejects_unsupported_npm_engine(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_oss_readiness")
    package_root = _write_js_package(
        tmp_path,
        dependencies={},
        lock_dependencies={},
        npm_engine=">=10",
    )
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "JS_PACKAGES", [package_root])

    assert tool.check_js_manifests() == ["packages/example: engines.npm must be >=11.5.1 <12"]


def test_js_manifest_check_rejects_external_lockfile_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_oss_readiness")
    package_root = _write_js_package(
        tmp_path,
        dependencies={},
        lock_dependencies={},
        lock_packages={
            "node_modules/escape": {
                "version": "1.0.0",
                "resolved": "../../../../outside-package",
            }
        },
    )
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "JS_PACKAGES", [package_root])

    assert tool.check_js_manifests() == [
        "packages/example: lock entry node_modules/escape uses an unsafe local path: "
        "../../../../outside-package"
    ]


def test_js_manifest_check_rejects_external_link_entry_without_resolved_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_oss_readiness")
    package_root = _write_js_package(
        tmp_path,
        dependencies={},
        lock_dependencies={},
        lock_packages={"../../../../outside-package": {"link": True}},
    )
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "JS_PACKAGES", [package_root])

    assert tool.check_js_manifests() == [
        "packages/example: lock entry ../../../../outside-package uses an unsafe "
        "local path: ../../../../outside-package"
    ]


def test_js_manifest_check_rejects_absolute_local_dependency(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_oss_readiness")
    absolute_dependency = f"file:{tmp_path / 'packages/shared'}"
    package_root = _write_js_package(
        tmp_path,
        dependencies={"shared": absolute_dependency},
        lock_dependencies={"shared": absolute_dependency},
    )
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "JS_PACKAGES", [package_root])

    assert tool.check_js_manifests() == [
        f"packages/example: shared uses an unsafe local path: {absolute_dependency}"
    ]


@pytest.mark.parametrize(
    "dependency",
    [r"C:\workspace\shared", r"file:C:\workspace\shared"],
)
def test_external_file_dependency_rejects_windows_absolute_paths(
    dependency: str,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_oss_readiness")
    tool.ROOT = tmp_path

    assert tool._is_external_file_dependency(Path("packages/example"), dependency)


def test_required_oss_files_must_be_nonempty_regular_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_oss_readiness")
    empty = Path("EMPTY.md")
    whitespace = Path("WHITESPACE.md")
    directory = Path("DIRECTORY.md")
    valid = Path("VALID.md")
    (tmp_path / empty).touch()
    (tmp_path / whitespace).write_text(" \n\t", encoding="utf-8")
    (tmp_path / directory).mkdir()
    (tmp_path / valid).write_text("content\n", encoding="utf-8")
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(
        tool,
        "REQUIRED_OSS_FILES",
        [empty, whitespace, directory, valid],
    )

    assert tool.check_required_files() == [
        "missing or empty OSS file: EMPTY.md",
        "missing or empty OSS file: WHITESPACE.md",
        "missing or empty OSS file: DIRECTORY.md",
    ]


def test_issue_routing_requires_private_security_contact(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_oss_readiness")
    config = tmp_path / tool.ISSUE_TEMPLATE_CONFIG
    config.parent.mkdir(parents=True)
    config.write_text("blank_issues_enabled: true\n", encoding="utf-8")
    monkeypatch.setattr(tool, "ROOT", tmp_path)

    assert tool.check_issue_routing() == [
        ".github/ISSUE_TEMPLATE/config.yml: blank public issues must be disabled",
        ".github/ISSUE_TEMPLATE/config.yml: missing private security advisory route",
    ]


def test_package_readmes_have_no_relative_repository_links() -> None:
    """PyPI, npm, and the VS Code Marketplace show a README without the repository around it."""
    manifests = [
        *(ROOT / "packages").rglob("pyproject.toml"),
        *(ROOT / "packages").rglob("package.json"),
    ]
    readmes = {
        manifest.parent / "README.md"
        for manifest in manifests
        if not {"node_modules", "e2e", "build", "dist", "target"} & set(manifest.parts)
    }
    links = [
        f"{readme.relative_to(ROOT).as_posix()}: {target}"
        for readme in sorted(readmes)
        if readme.is_file()
        for target in re.findall(r"\]\((\.\./[^)\s]*)\)", readme.read_text(encoding="utf-8"))
    ]

    assert links == []


def test_dependency_governance_requires_explicit_npm_11_spdx_sboms(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tool = _load_tool("check_oss_readiness")
    workflow = Path(".github/workflows/dependency-governance.yml")
    full_workflow = tmp_path / workflow
    full_workflow.parent.mkdir(parents=True)
    full_workflow.write_text(
        "npm sbom --prefix packages/example > sbom-example.json\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(tool, "ROOT", tmp_path)
    monkeypatch.setattr(tool, "DEPENDENCY_GOVERNANCE_WORKFLOW", workflow)
    monkeypatch.setattr(
        tool,
        "JS_SBOM_OUTPUTS",
        {Path("packages/example"): "sbom-example.json"},
    )

    assert tool.check_dependency_governance() == [
        ".github/workflows/dependency-governance.yml: missing locked runtime "
        "Python SBOM environment command",
        ".github/workflows/dependency-governance.yml: missing reproducible "
        "Python environment SBOM command",
        ".github/workflows/dependency-governance.yml: missing npm 11 SPDX "
        "SBOM runtime command for packages/example",
        ".github/workflows/dependency-governance.yml: missing dependency license policy command",
    ]


def test_the_metadata_of_each_package_passes_the_release_check() -> None:
    _load_tool("check_release_packages").check_metadata()


def test_an_artifact_names_the_license_of_its_vendored_files() -> None:
    tool = _load_tool("check_release_packages")
    metadata = "Name: stackemic-swagger\nLicense-Expression: MPL-2.0\nLicense-File: LICENSE\n"

    errors = "\n".join(tool._check_core_metadata(metadata, Path("swagger.whl")))

    assert "missing License-Expression: MPL-2.0 AND Apache-2.0" in errors
    assert "missing License-File: src/assets/NOTICE" in errors
