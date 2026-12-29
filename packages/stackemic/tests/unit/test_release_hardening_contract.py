from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[4]


def _workflow(name: str) -> dict:
    data = yaml.load(
        (ROOT / ".github/workflows" / name).read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    assert isinstance(data, dict)
    return data


def test_release_requires_security_gates_and_serialized_promotion() -> None:
    release = _workflow("release.yml")
    jobs = release["jobs"]

    assert release["concurrency"] == {
        "group": "stackemic-release-${{ github.ref }}",
        "cancel-in-progress": "false",
    }
    gates = {
        "codeql": "./.github/workflows/codeql.yml",
        "secret-scanning": "./.github/workflows/secret-scanning.yml",
        "dependency-governance": "./.github/workflows/dependency-governance.yml",
        "scorecards": "./.github/workflows/scorecards.yml",
    }
    for job_name, workflow in gates.items():
        assert jobs[job_name]["uses"] == workflow
    assert set(jobs["materialize"]["needs"]) == {
        "reservation",
        "validate",
        "container-baseline",
        *gates,
    }
    assert jobs["complete"]["concurrency"] == {
        "group": "stackemic-release-promotion",
        "cancel-in-progress": "false",
    }

    for name in gates.values():
        called = _workflow(Path(name).name)
        assert "workflow_call" in called["on"]
        for job in called["jobs"].values():
            assert int(job["timeout-minutes"]) > 0


def test_release_tools_artifacts_and_publish_jobs_are_hardened() -> None:
    release_path = ROOT / ".github/workflows/release.yml"
    release = _workflow("release.yml")
    text = release_path.read_text(encoding="utf-8")

    assert '"uv==0.13.6"' in text
    assert "pip install -U pip uv" not in text
    assert "pip install --upgrade pip uv" not in text
    assert "npm install --global npm@11.5.1" in text
    for name, job in release["jobs"].items():
        if "runs-on" in job:
            assert int(job["timeout-minutes"]) > 0, name

    assert "tools/generate_artifact_sbom.py" in text
    assert "cyclonedx-py environment" in text
    assert "--component-sbom" in text
    assert "--require-component sqlalchemy" in text
    assert "--require-component chokidar" in text
    assert "--require-component vscode-languageclient" in text
    assert "--require-component stackemic-lsp" in text
    assert "--validate-only build/release/container/image.spdx.json" in text
    assert "dist-release/python/*.whl" in text
    assert "dist-release/npm/*.tgz" in text
    assert "vscode-dist/*.vsix" in text
    assert "trivy image" in text
    assert "cosign sign --yes" in text
    assert "subject-digest:" in text
    assert "push-to-registry: true" in text
    assert "container-publish" in release["jobs"]["complete"]["needs"]
    assert set(release["jobs"]["release-gate"]["needs"]) == {
        "smoke-python",
        "smoke-sdist",
        "smoke-npm",
        "vscode-artifacts",
        "attest",
        "attest-vscode",
        "container-publish",
    }
    assert release["jobs"]["publish-foundation"]["needs"] == ["release-gate"]
    assert "candidate-$GITHUB_SHA" in text
    assert 'test "$REMOTE_DIGEST" = "$DIGEST"' in text
    assert 'docker push "$VERSION_REF"' in text
    assert "deploy/exercise_container_baseline.sh" in text
    assert 'gh release download "$RELEASE_TAG" --pattern "$name"' in text
    assert text.count('--predicate-type "https://spdx.dev/Document/v2.3"') >= 4

    assert "github/codeql-action/init@5595ccaf912efad79be6eef63a5619ff05969be3" in (
        ROOT / ".github/workflows/codeql.yml"
    ).read_text(encoding="utf-8")
    assert (
        "ghcr.io/ossf/scorecard-action@sha256:2dd6a6d60100f78ef24e14a47941d0087a524b4d3642041558239b1c6097c941"
        in (ROOT / ".github/workflows/scorecards.yml").read_text(encoding="utf-8")
    )


def _write_wheel(path: Path, *, name: str = "stackemic", version: str = "1.2.3") -> bytes:
    metadata = (
        "Metadata-Version: 2.4\n"
        f"Name: {name}\n"
        f"Version: {version}\n"
        "License-Expression: MPL-2.0\n"
        "Requires-Dist: SQLAlchemy>=2.0,<3\n"
        "\n"
    ).encode()
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{name}-{version}.dist-info/METADATA", metadata)
    return path.read_bytes()


def _write_npm_tarball(path: Path) -> bytes:
    package = json.dumps(
        {
            "name": "@lunisticai/stackemic",
            "version": "1.2.3",
            "license": "MPL-2.0",
            "dependencies": {"chokidar": "5.0.0"},
        }
    ).encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("package/package.json")
        info.size = len(package)
        archive.addfile(info, io.BytesIO(package))
    return path.read_bytes()


def _write_component_sbom(path: Path) -> None:
    path.write_text(
        json.dumps(
            {
                "spdxVersion": "SPDX-2.3",
                "dataLicense": "CC0-1.0",
                "SPDXID": "SPDXRef-DOCUMENT",
                "name": "resolved dependencies",
                "documentNamespace": "https://example.invalid/dependencies",
                "creationInfo": {
                    "created": "1970-01-01T00:00:00Z",
                    "creators": ["Tool: test"],
                },
                "packages": [
                    {
                        "SPDXID": "SPDXRef-SQLAlchemy",
                        "name": "SQLAlchemy",
                        "versionInfo": "2.0.43",
                        "downloadLocation": "NOASSERTION",
                        "filesAnalyzed": False,
                        "licenseConcluded": "MIT",
                        "licenseDeclared": "MIT",
                        "copyrightText": "NOASSERTION",
                        "externalRefs": [
                            {
                                "referenceCategory": "PACKAGE-MANAGER",
                                "referenceType": "purl",
                                "referenceLocator": "pkg:pypi/sqlalchemy@2.0.43",
                            }
                        ],
                    },
                    {
                        "SPDXID": "SPDXRef-chokidar",
                        "name": "chokidar",
                        "versionInfo": "5.0.0",
                        "downloadLocation": "NOASSERTION",
                        "filesAnalyzed": False,
                        "licenseConcluded": "MIT",
                        "licenseDeclared": "MIT",
                        "copyrightText": "NOASSERTION",
                        "externalRefs": [
                            {
                                "referenceCategory": "PACKAGE-MANAGER",
                                "referenceType": "purl",
                                "referenceLocator": "pkg:npm/chokidar@5.0.0",
                            }
                        ],
                    },
                ],
                "relationships": [],
            }
        ),
        encoding="utf-8",
    )


def test_artifact_sbom_describes_exact_components_and_bytes(tmp_path: Path) -> None:
    wheel = tmp_path / "stackemic-1.2.3-py3-none-any.whl"
    tarball = tmp_path / "lunisticai-stackemic-1.2.3.tgz"
    wheel_bytes = _write_wheel(wheel)
    _write_npm_tarball(tarball)
    components = tmp_path / "components.spdx.json"
    _write_component_sbom(components)
    output = tmp_path / "artifacts.spdx.json"

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/generate_artifact_sbom.py"),
            "--output",
            str(output),
            "--component-sbom",
            str(components),
            "--require-component",
            "sqlalchemy",
            "--require-component",
            "chokidar",
            str(wheel),
            str(tarball),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(output.read_text(encoding="utf-8"))
    packages = {item["name"].lower(): item for item in payload["packages"]}
    assert {"stackemic", "@lunisticai/stackemic", "sqlalchemy", "chokidar"} <= set(packages)
    assert packages["stackemic"]["checksums"] == [
        {"algorithm": "SHA256", "checksumValue": hashlib.sha256(wheel_bytes).hexdigest()}
    ]
    assert "files" not in payload
    for package in payload["packages"]:
        assert package["versionInfo"]
        assert package["licenseConcluded"] != "NOASSERTION"
        assert any(
            reference["referenceType"] == "purl"
            and f"@{package['versionInfo']}" in reference["referenceLocator"]
            for reference in package["externalRefs"]
        )


def test_artifact_sbom_reads_the_metadata_of_a_setuptools_source_distribution(
    tmp_path: Path,
) -> None:
    sdist = tmp_path / "stackemic-1.2.3.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        for name, version in (
            ("stackemic-1.2.3/PKG-INFO", "1.2.3"),
            # setuptools also keeps the metadata in the .egg-info directory.
            ("stackemic-1.2.3/src/stackemic.egg-info/PKG-INFO", "9.9.9"),
        ):
            metadata = (
                "Metadata-Version: 2.4\nName: stackemic\n"
                f"Version: {version}\nLicense-Expression: MPL-2.0\n"
            ).encode()
            member = tarfile.TarInfo(name)
            member.size = len(metadata)
            archive.addfile(member, io.BytesIO(metadata))
    output = tmp_path / "artifacts.spdx.json"

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/generate_artifact_sbom.py"),
            "--output",
            str(output),
            str(sdist),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    [package] = json.loads(output.read_text(encoding="utf-8"))["packages"]
    assert (package["name"], package["versionInfo"]) == ("stackemic", "1.2.3")


@pytest.mark.parametrize(("epoch", "accepted"), [("1", True), ("2", False)])
def test_artifact_sbom_reads_debian_epochs_and_every_license_file(
    tmp_path: Path, epoch: str, accepted: bool
) -> None:
    purls = {
        "bsdutils": f"pkg:deb/debian/bsdutils@2.41.5-0%2Bdeb13u1?arch=amd64&epoch={epoch}",
        "iroh": "pkg:pypi/iroh@1.2.0",
    }
    versions = {"bsdutils": "1:2.41.5-0+deb13u1", "iroh": "1.2.0"}
    components = tmp_path / "image.spdx.json"
    components.write_text(
        json.dumps(
            {
                "spdxVersion": "SPDX-2.3",
                "packages": [
                    {
                        "name": name,
                        "versionInfo": versions[name],
                        "externalRefs": [{"referenceType": "purl", "referenceLocator": purl}],
                    }
                    for name, purl in purls.items()
                ],
            }
        ),
        encoding="utf-8",
    )
    arguments: list[str] = []
    for name, purl in purls.items():
        overrides = tmp_path / f"{name}.json"
        overrides.write_text(json.dumps({purl: {"licenses": ["MIT"]}}), encoding="utf-8")
        arguments += ["--license-overrides", str(overrides)]

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/generate_artifact_sbom.py"),
            "--output",
            str(tmp_path / "out.spdx.json"),
            "--components-only",
            "--component-sbom",
            str(components),
            *arguments,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert (result.returncode == 0) is accepted, result.stdout + result.stderr
    assert accepted or "bsdutils purl does not match its version" in result.stderr


@pytest.mark.skipif(shutil.which("sha256sum") is None, reason="needs sha256sum")
def test_the_release_digest_file_is_readable_by_sha256sum(tmp_path: Path) -> None:
    [step] = [
        step
        for step in _workflow("release.yml")["jobs"]["materialize"]["steps"]
        if step.get("name") == "Prepare the immutable bundle digest"
    ]
    archive = "stackemic-release-v1.2.3.tar.gz"
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / archive).write_bytes(b"bundle")
    environment = {**os.environ, "ARCHIVE_NAME": archive, "DIGEST_NAME": f"{archive}.sha256"}

    subprocess.run(["bash", "-c", step["run"]], cwd=tmp_path, env=environment, check=True)
    result = subprocess.run(
        ["sha256sum", "-c", f"{archive}.sha256"],
        cwd=tmp_path / "dist",
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr


def test_artifact_sbom_expands_globs_without_shell_support(tmp_path: Path) -> None:
    for name in ("one.vsix", "two.vsix"):
        with zipfile.ZipFile(tmp_path / name, "w") as archive:
            archive.writestr(
                "extension/package.json",
                json.dumps(
                    {
                        "name": "stackemic",
                        "publisher": "stackemic",
                        "version": "1.2.3",
                        "license": "MPL-2.0",
                    }
                ),
            )
    output = tmp_path / "vscode.spdx.json"

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/generate_artifact_sbom.py"),
            "--output",
            str(output),
            str(tmp_path / "*.vsix"),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert {item["packageFileName"] for item in payload["packages"]} == {
        "one.vsix",
        "two.vsix",
    }


def test_artifact_sbom_extracts_nested_wheel_components_from_vsix(tmp_path: Path) -> None:
    vsix = tmp_path / "stackemic.vsix"
    wheel = tmp_path / "stackemic_lsp-1.2.3-py3-none-any.whl"
    wheel_bytes = _write_wheel(wheel, name="stackemic-lsp")
    with zipfile.ZipFile(vsix, "w") as archive:
        archive.writestr(
            "extension/package.json",
            json.dumps(
                {
                    "name": "stackemic",
                    "publisher": "stackemic",
                    "version": "1.2.3",
                    "license": "MPL-2.0",
                }
            ),
        )
        archive.writestr("extension/server/wheelhouse/stackemic_lsp.whl", wheel_bytes)
    output = tmp_path / "vscode.spdx.json"

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/generate_artifact_sbom.py"),
            "--output",
            str(output),
            "--require-component",
            "stackemic-lsp",
            str(vsix),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(output.read_text(encoding="utf-8"))
    packages = {item["name"]: item for item in payload["packages"]}
    assert {"stackemic-vscode", "stackemic-lsp"} <= set(packages)
    assert packages["stackemic-lsp"]["versionInfo"] == "1.2.3"
    assert packages["stackemic-lsp"]["licenseConcluded"] == "MPL-2.0"
    assert "files" not in payload


def test_artifact_sbom_rejects_file_inventory_as_component_sbom(tmp_path: Path) -> None:
    inventory = tmp_path / "inventory.spdx.json"
    inventory.write_text(
        json.dumps(
            {
                "spdxVersion": "SPDX-2.3",
                "dataLicense": "CC0-1.0",
                "SPDXID": "SPDXRef-DOCUMENT",
                "name": "file inventory",
                "documentNamespace": "https://example.invalid/files",
                "creationInfo": {
                    "created": "1970-01-01T00:00:00Z",
                    "creators": ["Tool: old-file-inventory"],
                },
                "packages": [
                    {
                        "SPDXID": "SPDXRef-Artifact",
                        "name": "artifact.whl",
                        "downloadLocation": "NOASSERTION",
                        "filesAnalyzed": True,
                        "licenseConcluded": "NOASSERTION",
                        "licenseDeclared": "NOASSERTION",
                        "copyrightText": "NOASSERTION",
                    }
                ],
                "files": [{"SPDXID": "SPDXRef-File", "fileName": "module.py"}],
                "relationships": [],
            }
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "tools/generate_artifact_sbom.py"),
            "--validate-only",
            str(inventory),
            "--minimum-components",
            "1",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == 1
    assert "versioned purl" in result.stderr


def test_release_recovery_document_covers_partial_publication() -> None:
    text = (ROOT / "docs/developer/03-operations/03-release-recovery.md").read_text(
        encoding="utf-8"
    )
    for required in ("partial release", "yank", "npm deprecate", "GitHub Release", "container"):
        assert required.lower() in text.lower()


def test_release_documentation_describes_component_attestations() -> None:
    text = (
        (ROOT / "docs/developer/03-operations/02-releasing.md").read_text(encoding="utf-8").lower()
    )
    for required in (
        "component-level",
        "versioned purl",
        "license conclusion",
        "resolved dependency",
        "nested wheels",
    ):
        assert required in text
