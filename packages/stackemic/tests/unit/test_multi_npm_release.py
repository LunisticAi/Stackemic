from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from tools.check_npm_pack_manifest import check_pack_manifest, check_package_release_contract
from tools.check_release_versions import check_devtools_cli_version
from tools.release_bundle import NPM_PROJECTS, ReleaseBundleError, _npm_artifacts

VERSION = "0.3.0"


def _npm_manifest(root: Path) -> dict:
    artifacts = []
    for project in NPM_PROJECTS:
        filename = f"{project.removeprefix('@').replace('/', '-')}-0.3.0.tgz"
        path = root / "npm" / filename
        path.parent.mkdir(exist_ok=True)
        package_json = json.dumps(
            {"name": project, "version": VERSION, "license": "MPL-2.0"}
        ).encode()
        with tarfile.open(path, "w:gz") as archive:
            info = tarfile.TarInfo("package/package.json")
            info.size = len(package_json)
            archive.addfile(info, io.BytesIO(package_json))
        content = path.read_bytes()
        artifacts.append(
            {
                "ecosystem": "npm",
                "project": project,
                "version": VERSION,
                "stage": "npm",
                "kind": "tarball",
                "path": f"npm/{filename}",
                "sha256": hashlib.sha256(content).hexdigest(),
                "size": len(content),
            }
        )
    return {"artifacts": artifacts}


def test_npm_projects_have_explicit_publish_order() -> None:
    assert NPM_PROJECTS == (
        "@lunisticai/stackemic",
        "@lunisticai/stackemic-webmcp",
        "@lunisticai/stackemic-tanstack",
        "@lunisticai/stackemic-devtools",
    )


def test_bundle_npm_inventory_requires_both_projects(tmp_path: Path) -> None:
    _npm_manifest(tmp_path)
    assert [item["project"] for item in _npm_artifacts(tmp_path, VERSION)] == list(NPM_PROJECTS)

    (tmp_path / "npm" / "lunisticai-stackemic-webmcp-0.3.0.tgz").unlink()
    with pytest.raises(ReleaseBundleError, match="expected 4 npm tarballs"):
        _npm_artifacts(tmp_path, VERSION)


def test_bundle_npm_inventory_rejects_duplicate_project_identity(tmp_path: Path) -> None:
    _npm_manifest(tmp_path)
    duplicate = tmp_path / "npm" / "stackemic-devtools-duplicate.tgz"
    duplicate.write_bytes((tmp_path / "npm" / "lunisticai-stackemic-0.3.0.tgz").read_bytes())
    with pytest.raises(ReleaseBundleError, match="duplicate npm tarball"):
        _npm_artifacts(tmp_path, VERSION)


def test_devtools_release_contract_accepts_public_bin_and_empty_dependencies() -> None:
    package = {
        "name": "@lunisticai/stackemic-devtools",
        "private": False,
        "license": "MPL-2.0",
        "publishConfig": {"access": "public"},
        "bin": {"stackemic-devtools": "./dist/server/cli.js"},
        "files": ["dist", "README.md", "LICENSE"],
        "dependencies": {},
    }
    assert check_package_release_contract(package, "@lunisticai/stackemic-devtools") == []
    package["dependencies"] = {"@lunisticai/stackemic": "file:../../clients/typescript"}
    assert check_package_release_contract(package, "@lunisticai/stackemic-devtools") == [
        "@lunisticai/stackemic-devtools: dependencies.@lunisticai/stackemic must not use a local path"
    ]


def test_devtools_cli_version_matches_package_version() -> None:
    assert check_devtools_cli_version("0.3.0", "export const DEVTOOLS_VERSION = '0.3.0'") == []
    assert check_devtools_cli_version("0.3.0", "export const DEVTOOLS_VERSION = '0.2.0'") == [
        "DevTools CLI version 0.2.0 does not match package version 0.3.0"
    ]
    assert (
        check_devtools_cli_version(
            "0.3.0",
            "function readPackageVersion() { return metadata.version }\n"
            "export const DEVTOOLS_VERSION = readPackageVersion() // package.json",
        )
        == []
    )


def test_pack_manifest_accepts_prepare_output_before_json(tmp_path: Path) -> None:
    package_json = tmp_path / "package.json"
    package_json.write_text(
        json.dumps(
            {
                "name": "@lunisticai/stackemic-devtools",
                "version": VERSION,
                "bin": {"stackemic-devtools": "./dist/server/cli.js"},
            }
        ),
        encoding="utf-8",
    )
    manifest = tmp_path / "pack.json"
    manifest.write_text(
        "build output\n"
        + json.dumps(
            [
                {
                    "name": "@lunisticai/stackemic-devtools",
                    "version": VERSION,
                    "files": [
                        {"path": "package.json"},
                        {"path": "dist/server/cli.js"},
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )

    report = check_pack_manifest(manifest, package_json)

    assert report["required_entries"] == ["dist/server/cli.js"]
