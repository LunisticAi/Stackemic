from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

import tools.release_bundle as release_bundle_module
from tools.release_bundle import (
    EXPECTED_PYTHON_PROJECTS,
    NPM_PROJECTS,
    PYTHON_PROJECT_STAGES,
    ReleaseBundleError,
    create_archive,
    create_release_bundle,
    extract_archive,
    load_manifest,
    release_reservation_state,
    verify_release_bundle,
)

VERSION = "0.3.0"
TAG = f"v{VERSION}"
COMMIT = "a" * 40


def test_release_stages_publish_core_before_plugins() -> None:
    assert PYTHON_PROJECT_STAGES["stackemic-core"] == "foundation"
    for plugin in (
        "stackemic-audit",
        "stackemic-events",
        "stackemic-logging",
        "stackemic-middleware",
        "stackemic-ratelimit",
        "stackemic-soft-delete",
        "stackemic-timestamps",
        "stackemic-commands",
        "stackemic-files",
        "stackemic-git",
        "stackemic-projects",
    ):
        assert PYTHON_PROJECT_STAGES[plugin] == "core"
    assert PYTHON_PROJECT_STAGES["stackemic"] == "optional"
    for plugin in (
        "stackemic-auth",
        "stackemic-caching",
        "stackemic-idempotency",
        "stackemic-push",
        "stackemic-telemetry",
    ):
        assert PYTHON_PROJECT_STAGES[plugin] == "core"


@pytest.mark.parametrize(
    ("archive_count", "digest_count", "expected"),
    [
        (0, 0, "none"),
        (1, 0, "archive_only"),
        (1, 1, "complete"),
    ],
)
def test_release_reservation_state_machine_accepts_only_resumable_states(
    archive_count: int,
    digest_count: int,
    expected: str,
) -> None:
    assert release_reservation_state(archive_count, digest_count) == expected


@pytest.mark.parametrize(
    ("archive_count", "digest_count"),
    [(0, 1), (0, 2), (1, 2), (2, 0), (2, 1), (2, 2), (-1, 0), (0, -1)],
)
def test_release_reservation_state_machine_rejects_ambiguous_states(
    archive_count: int,
    digest_count: int,
) -> None:
    with pytest.raises(ReleaseBundleError, match="invalid immutable release asset state"):
        release_reservation_state(archive_count, digest_count)


def _write_npm_tarball(
    path: Path,
    *,
    project: str,
    version: str = VERSION,
) -> None:
    package_json = json.dumps(
        {
            "name": project,
            "version": version,
            "license": "MPL-2.0",
        }
    ).encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("package/package.json")
        info.size = len(package_json)
        archive.addfile(info, io.BytesIO(package_json))


def _complete_artifact_tree(root: Path) -> None:
    python_dir = root / "python"
    npm_dir = root / "npm"
    python_dir.mkdir(parents=True, exist_ok=True)
    npm_dir.mkdir(exist_ok=True)
    for project in EXPECTED_PYTHON_PROJECTS:
        stem = project.replace("-", "_")
        (python_dir / f"{stem}-{VERSION}-py3-none-any.whl").write_bytes(f"{project}:wheel".encode())
        (python_dir / f"{stem}-{VERSION}.tar.gz").write_bytes(f"{project}:sdist".encode())
    for project in NPM_PROJECTS:
        _write_npm_tarball(
            npm_dir / f"stackemic-{project.removeprefix('@stackemic/')}-{VERSION}.tgz",
            project=project,
        )


def _write_component_sbom(root: Path) -> Path:
    path = root.parent / f"{root.name}-components.spdx.json"
    names = ["stackemic", "sqlalchemy", "chokidar"] + [
        f"runtime-dependency-{index}"
        for index in range(len(EXPECTED_PYTHON_PROJECTS) * 2 + len(NPM_PROJECTS) - 3)
    ]
    packages = []
    for index, name in enumerate(names, start=1):
        package_type = "npm" if name == "chokidar" else "pypi"
        packages.append(
            {
                "SPDXID": f"SPDXRef-Package-{index}",
                "name": name,
                "versionInfo": VERSION,
                "downloadLocation": "NOASSERTION",
                "filesAnalyzed": False,
                "licenseConcluded": "MIT",
                "licenseDeclared": "MIT",
                "copyrightText": "NOASSERTION",
                "externalRefs": [
                    {
                        "referenceCategory": "PACKAGE-MANAGER",
                        "referenceType": "purl",
                        "referenceLocator": f"pkg:{package_type}/{name}@{VERSION}",
                    }
                ],
            }
        )
    path.write_text(
        json.dumps(
            {
                "spdxVersion": "SPDX-2.3",
                "dataLicense": "CC0-1.0",
                "SPDXID": "SPDXRef-DOCUMENT",
                "name": "release components",
                "documentNamespace": f"https://example.invalid/{root.name}",
                "creationInfo": {
                    "created": "1970-01-01T00:00:00Z",
                    "creators": ["Tool: test"],
                },
                "packages": packages,
                "relationships": [],
            }
        ),
        encoding="utf-8",
    )
    return path


def _create_bundle(root: Path) -> Path:
    return create_release_bundle(
        root,
        version=VERSION,
        tag=TAG,
        commit=COMMIT,
        component_sbom=_write_component_sbom(root),
    )


def test_release_bundle_is_complete_checksummed_and_sbom_described(
    tmp_path: Path,
) -> None:
    _complete_artifact_tree(tmp_path)

    manifest_path = _create_bundle(tmp_path)
    manifest = load_manifest(manifest_path)
    verify_release_bundle(
        tmp_path,
        expected_version=VERSION,
        expected_tag=TAG,
        expected_commit=COMMIT,
    )

    assert len(manifest["artifacts"]) == len(EXPECTED_PYTHON_PROJECTS) * 2 + len(NPM_PROJECTS)
    assert {
        artifact["stage"] for artifact in manifest["artifacts"] if artifact["ecosystem"] == "python"
    } == {"foundation", "core", "optional"}
    assert {
        artifact["path"] for artifact in manifest["artifacts"] if artifact["ecosystem"] == "npm"
    } == {
        f"npm/stackemic-{project.removeprefix('@stackemic/')}-{VERSION}.tgz"
        for project in NPM_PROJECTS
    }
    assert (tmp_path / "checksums.sha256").is_file()
    sbom = json.loads((tmp_path / "release.spdx.json").read_text(encoding="utf-8"))
    assert sbom["spdxVersion"] == "SPDX-2.3"
    assert len(sbom["packages"]) == len(EXPECTED_PYTHON_PROJECTS) * 2 + len(NPM_PROJECTS)
    names = {package["name"] for package in sbom["packages"]}
    assert {"stackemic", "sqlalchemy", "chokidar"} <= names
    assert all(package["licenseConcluded"] != "NOASSERTION" for package in sbom["packages"])


def test_release_bundle_control_files_are_immutable_once_created(
    tmp_path: Path,
) -> None:
    _complete_artifact_tree(tmp_path)
    _create_bundle(tmp_path)

    with pytest.raises(ReleaseBundleError, match="immutable control files"):
        _create_bundle(tmp_path)


def test_release_bundle_verification_rejects_noncanonical_sbom_identity(
    tmp_path: Path,
) -> None:
    _complete_artifact_tree(tmp_path)
    _create_bundle(tmp_path)
    sbom_path = tmp_path / "release.spdx.json"
    sbom = json.loads(sbom_path.read_text(encoding="utf-8"))
    stackemic_package = next(
        package for package in sbom["packages"] if package["name"] == "stackemic"
    )
    stackemic_package["externalRefs"][0]["referenceLocator"] = "pkg:pypi/stackemic"
    sbom_path.write_text(
        json.dumps(sbom, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    checksums_path = tmp_path / "checksums.sha256"
    checksum_lines = checksums_path.read_text(encoding="utf-8").splitlines()
    replacement = hashlib.sha256(sbom_path.read_bytes()).hexdigest()
    checksums_path.write_text(
        "\n".join(
            (f"{replacement}  *release.spdx.json" if line.endswith("*release.spdx.json") else line)
            for line in checksum_lines
        )
        + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ReleaseBundleError, match="component SBOM"):
        verify_release_bundle(tmp_path)


def test_release_bundle_rejects_missing_extra_and_corrupt_artifacts(
    tmp_path: Path,
) -> None:
    _complete_artifact_tree(tmp_path)
    missing = next((tmp_path / "python").glob("stackemic_auth-*.whl"))
    missing.unlink()
    expected_count = len(EXPECTED_PYTHON_PROJECTS) * 2
    with pytest.raises(ReleaseBundleError, match=rf"expected {expected_count} Python artifacts"):
        _create_bundle(tmp_path)

    _complete_artifact_tree(tmp_path)
    (tmp_path / "python" / "unexpected-0.3.0.tar.gz").write_bytes(b"unexpected")
    with pytest.raises(ReleaseBundleError, match=rf"expected {expected_count} Python artifacts"):
        _create_bundle(tmp_path)

    (tmp_path / "python" / "unexpected-0.3.0.tar.gz").unlink()
    _create_bundle(tmp_path)
    artifact = next((tmp_path / "python").glob("stackemic_auth-*.whl"))
    artifact.write_bytes(b"x" * artifact.stat().st_size)
    with pytest.raises(ReleaseBundleError, match="digest mismatch"):
        verify_release_bundle(tmp_path)


def test_release_archive_round_trip_preserves_exact_bundle(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    _complete_artifact_tree(bundle)
    _create_bundle(bundle)
    archive = tmp_path / f"stackemic-release-{TAG}.tar.gz"

    create_archive(bundle, archive)
    extracted = tmp_path / "extracted"
    extract_archive(
        archive,
        extracted,
        expected_version=VERSION,
        expected_tag=TAG,
        expected_commit=COMMIT,
    )

    assert (extracted / "release-manifest.json").is_file()
    assert (extracted / "python").is_dir()
    assert (extracted / "npm").is_dir()
    verify_release_bundle(extracted)


def _write_release_archive(
    path: Path,
    members: list[tuple[tarfile.TarInfo, bytes]],
) -> None:
    with tarfile.open(path, "w:gz") as archive:
        for info, payload in members:
            archive.addfile(info, io.BytesIO(payload) if info.isfile() else None)


@pytest.mark.parametrize("name", ["../escape", "/absolute", "nested/../../escape"])
def test_release_archive_rejects_path_traversal_before_extraction(
    tmp_path: Path,
    name: str,
) -> None:
    archive = tmp_path / "unsafe.tar.gz"
    info = tarfile.TarInfo(name)
    info.size = 1
    _write_release_archive(archive, [(info, b"x")])
    output = tmp_path / "output"

    with pytest.raises(ReleaseBundleError, match="unsafe artifact path"):
        extract_archive(archive, output)

    assert not output.exists()
    assert not (tmp_path / "escape").exists()


def test_release_archive_rejects_links_and_special_members(tmp_path: Path) -> None:
    for member_type in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
        archive = tmp_path / f"unsafe-{member_type!r}.tar.gz"
        info = tarfile.TarInfo("unsafe-member")
        info.type = member_type
        info.linkname = "target"
        _write_release_archive(archive, [(info, b"")])

        with pytest.raises(ReleaseBundleError, match="non-file member"):
            extract_archive(archive, tmp_path / f"output-{member_type!r}")


def test_release_archive_rejects_duplicate_members_before_extraction(tmp_path: Path) -> None:
    archive = tmp_path / "duplicate.tar.gz"
    first = tarfile.TarInfo("duplicate")
    first.size = 1
    second = tarfile.TarInfo("duplicate")
    second.size = 1
    _write_release_archive(archive, [(first, b"a"), (second, b"b")])

    with pytest.raises(ReleaseBundleError, match="duplicate member"):
        extract_archive(archive, tmp_path / "output")


def test_release_archive_rejects_oversized_and_bomb_members_before_extraction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(release_bundle_module, "MAX_ARCHIVE_MEMBER_SIZE", 32)
    monkeypatch.setattr(release_bundle_module, "MAX_ARCHIVE_TOTAL_SIZE", 64)
    archive = tmp_path / "bomb.tar.gz"
    payload = b"x" * 128
    info = tarfile.TarInfo("bomb")
    info.size = len(payload)
    _write_release_archive(archive, [(info, payload)])

    with pytest.raises(ReleaseBundleError, match="member size limit"):
        extract_archive(archive, tmp_path / "output")


def test_release_archive_rejects_member_count_and_total_size_limits(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(release_bundle_module, "MAX_ARCHIVE_MEMBERS", 3)
    monkeypatch.setattr(release_bundle_module, "MAX_ARCHIVE_MEMBER_SIZE", 16)
    monkeypatch.setattr(release_bundle_module, "MAX_ARCHIVE_TOTAL_SIZE", 5)
    members: list[tuple[tarfile.TarInfo, bytes]] = []
    for index in range(3):
        payload = b"xx"
        info = tarfile.TarInfo(f"member-{index}")
        info.size = len(payload)
        members.append((info, payload))
    archive = tmp_path / "many.tar.gz"
    _write_release_archive(archive, members)

    with pytest.raises(ReleaseBundleError, match="total size limit"):
        extract_archive(archive, tmp_path / "total-output")

    monkeypatch.setattr(release_bundle_module, "MAX_ARCHIVE_MEMBERS", 2)
    monkeypatch.setattr(release_bundle_module, "MAX_ARCHIVE_TOTAL_SIZE", 64)
    with pytest.raises(ReleaseBundleError, match="member count limit"):
        extract_archive(archive, tmp_path / "count-output")
