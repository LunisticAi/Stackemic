from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import tarfile
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from tools.client_package_inventory import discover_linked_client_packages
from tools.generate_artifact_sbom import validate_spdx_document

REPOSITORY = "LunisticAi/Stackemic"
MANIFEST_NAME = "release-manifest.json"
CHECKSUMS_NAME = "checksums.sha256"
SBOM_NAME = "release.spdx.json"
EXPECTED_PYTHON_PROJECTS = (
    "stackemic-core",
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
    "stackemic",
    "stackemic-auth",
    "stackemic-caching",
    "stackemic-idempotency",
    "stackemic-push",
    "stackemic-telemetry",
    "stackemic-cli",
    "stackemic-fastapi",
    "stackemic-fastmcp",
    "stackemic-lancedb",
    "stackemic-sqlite-vectors",
    "stackemic-iroh",
    "stackemic-webmcp",
    "stackemic-push-relay",
    "stackemic-lsp",
    "stackemic-mcp",
    "stackemic-starlette",
    "stackemic-swagger",
)
PYTHON_PROJECT_STAGES = {
    "stackemic-core": "foundation",
    "stackemic-audit": "core",
    "stackemic-events": "core",
    "stackemic-logging": "core",
    "stackemic-middleware": "core",
    "stackemic-ratelimit": "core",
    "stackemic-soft-delete": "core",
    "stackemic-timestamps": "core",
    "stackemic-commands": "core",
    "stackemic-files": "core",
    "stackemic-git": "core",
    "stackemic-projects": "core",
    "stackemic": "optional",
    "stackemic-auth": "core",
    "stackemic-caching": "core",
    "stackemic-idempotency": "core",
    "stackemic-push": "core",
    "stackemic-telemetry": "core",
    "stackemic-cli": "optional",
    "stackemic-fastapi": "optional",
    "stackemic-fastmcp": "optional",
    "stackemic-lancedb": "optional",
    "stackemic-sqlite-vectors": "optional",
    "stackemic-iroh": "optional",
    "stackemic-webmcp": "optional",
    "stackemic-push-relay": "optional",
    "stackemic-lsp": "optional",
    "stackemic-mcp": "optional",
    "stackemic-starlette": "optional",
    "stackemic-swagger": "optional",
}
ROOT = Path(__file__).resolve().parents[1]
LINKED_CLIENT_PACKAGES = discover_linked_client_packages(ROOT)
NPM_PROJECTS = (
    "@lunisticai/stackemic",
    *(package.name for package in LINKED_CLIENT_PACKAGES),
    "@lunisticai/stackemic-tanstack",
    "@lunisticai/stackemic-devtools",
)
_CONTROL_FILES = (MANIFEST_NAME, SBOM_NAME, CHECKSUMS_NAME)
_COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
MAX_ARCHIVE_COMPRESSED_SIZE = 1024 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 256
MAX_ARCHIVE_MEMBER_SIZE = 512 * 1024 * 1024
MAX_ARCHIVE_TOTAL_SIZE = 2 * 1024 * 1024 * 1024


class ReleaseBundleError(ValueError):
    pass


def release_reservation_state(archive_count: int, digest_count: int) -> str:
    """Return the resumable state for an immutable release reservation."""
    states = {
        (0, 0): "none",
        (1, 0): "archive_only",
        (1, 1): "complete",
    }
    try:
        return states[(archive_count, digest_count)]
    except KeyError as exc:
        raise ReleaseBundleError(
            f"invalid immutable release asset state: archive={archive_count} digest={digest_count}"
        ) from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _artifact_record(
    bundle_root: Path,
    path: Path,
    *,
    ecosystem: str,
    project: str,
    version: str,
    stage: str,
    kind: str,
) -> dict[str, Any]:
    relative = path.relative_to(bundle_root).as_posix()
    return {
        "ecosystem": ecosystem,
        "project": project,
        "version": version,
        "stage": stage,
        "kind": kind,
        "path": relative,
        "sha256": _sha256(path),
        "size": path.stat().st_size,
    }


def _python_artifacts(bundle_root: Path, version: str) -> list[dict[str, Any]]:
    from packaging.utils import parse_sdist_filename, parse_wheel_filename
    from packaging.version import Version

    python_dir = bundle_root / "python"
    paths = sorted(
        (
            *python_dir.glob("*.whl"),
            *python_dir.glob("*.tar.gz"),
        ),
        key=lambda path: path.name,
    )
    expected_count = len(EXPECTED_PYTHON_PROJECTS) * 2
    if len(paths) != expected_count:
        raise ReleaseBundleError(f"expected {expected_count} Python artifacts, found {len(paths)}")

    records: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    expected_version = Version(version)
    for path in paths:
        try:
            if path.name.endswith(".whl"):
                parsed_project, artifact_version, _, _ = parse_wheel_filename(path.name)
                kind = "wheel"
            else:
                parsed_project, artifact_version = parse_sdist_filename(path.name)
                kind = "sdist"
        except Exception as exc:
            raise ReleaseBundleError(f"invalid Python distribution filename: {path.name}") from exc
        project = str(parsed_project)
        if project not in PYTHON_PROJECT_STAGES:
            raise ReleaseBundleError(f"unexpected Python project: {project}")
        if artifact_version != expected_version:
            raise ReleaseBundleError(
                f"{path.name}: version {artifact_version} does not equal {version}"
            )
        identity = (project, kind)
        if identity in seen:
            raise ReleaseBundleError(f"duplicate {kind} distribution for Python project {project}")
        seen.add(identity)
        records.append(
            _artifact_record(
                bundle_root,
                path,
                ecosystem="python",
                project=project,
                version=version,
                stage=PYTHON_PROJECT_STAGES[project],
                kind=kind,
            )
        )

    expected = {
        (project, kind) for project in EXPECTED_PYTHON_PROJECTS for kind in ("wheel", "sdist")
    }
    if seen != expected:
        missing = sorted(expected - seen)
        unexpected = sorted(seen - expected)
        raise ReleaseBundleError(
            f"invalid Python artifact set; missing={missing}, unexpected={unexpected}"
        )
    return records


def _read_npm_identity(path: Path) -> tuple[str, str, str]:
    try:
        with tarfile.open(path, "r:gz") as archive:
            package_member = archive.getmember("package/package.json")
            handle = archive.extractfile(package_member)
            if handle is None:
                raise ReleaseBundleError(f"{path.name}: package/package.json is unreadable")
            package = json.loads(handle.read())
    except (KeyError, tarfile.TarError, json.JSONDecodeError) as exc:
        raise ReleaseBundleError(f"{path.name}: invalid npm package tarball") from exc
    return (
        str(package.get("name", "")),
        str(package.get("version", "")),
        str(package.get("license", "")),
    )


def _npm_artifacts(bundle_root: Path, version: str) -> list[dict[str, Any]]:
    npm_paths = sorted((bundle_root / "npm").glob("*.tgz"))
    records_by_project: dict[str, dict[str, Any]] = {}
    for path in npm_paths:
        project, artifact_version, license_value = _read_npm_identity(path)
        if project not in NPM_PROJECTS:
            raise ReleaseBundleError(f"{path.name}: unexpected npm package {project}")
        if project in records_by_project:
            raise ReleaseBundleError(f"duplicate npm tarball for project {project}")
        if artifact_version != version:
            raise ReleaseBundleError(
                f"{path.name}: version {artifact_version} does not equal {version}"
            )
        if license_value != "MPL-2.0":
            raise ReleaseBundleError(f"{path.name}: npm package license must be MPL-2.0")
        records_by_project[project] = _artifact_record(
            bundle_root,
            path,
            ecosystem="npm",
            project=project,
            version=version,
            stage="npm",
            kind="tarball",
        )
    if len(npm_paths) != len(NPM_PROJECTS):
        raise ReleaseBundleError(
            f"expected {len(NPM_PROJECTS)} npm tarballs, found {len(npm_paths)}"
        )
    missing = [project for project in NPM_PROJECTS if project not in records_by_project]
    if missing:
        raise ReleaseBundleError(f"missing npm projects: {missing}")
    return [records_by_project[project] for project in NPM_PROJECTS]


def _sort_artifacts(artifacts: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    stage_order = {"foundation": 0, "core": 1, "optional": 2, "npm": 3}
    kind_order = {"wheel": 0, "sdist": 1, "tarball": 2}
    return sorted(
        artifacts,
        key=lambda artifact: (
            stage_order[str(artifact["stage"])],
            str(artifact["project"]),
            kind_order[str(artifact["kind"])],
            str(artifact["path"]),
        ),
    )


def _write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _checksum_paths(bundle_root: Path, manifest: dict[str, Any]) -> list[Path]:
    return [
        *(bundle_root / artifact["path"] for artifact in manifest["artifacts"]),
        bundle_root / MANIFEST_NAME,
        bundle_root / SBOM_NAME,
    ]


def _write_checksums(bundle_root: Path, manifest: dict[str, Any]) -> None:
    paths = sorted(
        _checksum_paths(bundle_root, manifest),
        key=lambda path: path.relative_to(bundle_root).as_posix(),
    )
    lines = [f"{_sha256(path)}  *{path.relative_to(bundle_root).as_posix()}" for path in paths]
    (bundle_root / CHECKSUMS_NAME).write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8",
    )


def _validate_release_identity(
    version: str,
    tag: str,
    commit: str,
    source_date_epoch: int,
) -> None:
    if not version or version.startswith("v"):
        raise ReleaseBundleError(f"invalid release version: {version!r}")
    if tag != f"v{version}":
        raise ReleaseBundleError(f"release tag {tag!r} must exactly equal v{version}")
    if not _COMMIT_PATTERN.fullmatch(commit):
        raise ReleaseBundleError("release commit must be a lowercase 40-character Git SHA")
    if source_date_epoch < 0:
        raise ReleaseBundleError("source date epoch must be non-negative")


def create_release_bundle(
    bundle_root: Path,
    *,
    version: str,
    tag: str,
    commit: str,
    component_sbom: Path,
    source_date_epoch: int = 0,
) -> Path:
    bundle_root = bundle_root.resolve()
    _validate_release_identity(version, tag, commit, source_date_epoch)
    existing_control_files = [
        name
        for name in _CONTROL_FILES
        if (bundle_root / name).exists() or (bundle_root / name).is_symlink()
    ]
    if existing_control_files:
        raise ReleaseBundleError(
            f"release bundle immutable control files already exist: {existing_control_files}"
        )
    for directory in ("python", "npm"):
        if not (bundle_root / directory).is_dir():
            raise ReleaseBundleError(f"release bundle is missing the {directory}/ directory")

    artifacts = _sort_artifacts(
        (
            *_python_artifacts(bundle_root, version),
            *_npm_artifacts(bundle_root, version),
        )
    )
    manifest = {
        "schema_version": 1,
        "release": {
            "version": version,
            "tag": tag,
            "commit": commit,
            "repository": REPOSITORY,
            "source_date_epoch": source_date_epoch,
        },
        "artifacts": artifacts,
    }
    manifest_path = bundle_root / MANIFEST_NAME
    _write_json(manifest_path, manifest)
    try:
        component_document = json.loads(component_sbom.read_text(encoding="utf-8"))
        validate_spdx_document(
            component_document,
            required_components=["stackemic", "sqlalchemy", "chokidar"],
            minimum_components=len(artifacts),
        )
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ReleaseBundleError("release component SBOM is invalid") from exc
    shutil.copyfile(component_sbom, bundle_root / SBOM_NAME)
    _write_checksums(bundle_root, manifest)
    verify_release_bundle(
        bundle_root,
        expected_version=version,
        expected_tag=tag,
        expected_commit=commit,
    )
    return manifest_path


def load_manifest(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseBundleError(f"unable to load release manifest: {path}") from exc
    if not isinstance(value, dict):
        raise ReleaseBundleError("release manifest must be a JSON object")
    return value


def _safe_relative_path(value: object) -> PurePosixPath:
    if not isinstance(value, str) or not value:
        raise ReleaseBundleError(f"invalid artifact path: {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "." in path.parts:
        raise ReleaseBundleError(f"unsafe artifact path: {value}")
    return path


def _expected_manifest_identity(
    manifest: dict[str, Any],
    *,
    expected_version: str | None,
    expected_tag: str | None,
    expected_commit: str | None,
) -> None:
    if manifest.get("schema_version") != 1:
        raise ReleaseBundleError("unsupported release manifest schema")
    release = manifest.get("release")
    if not isinstance(release, dict):
        raise ReleaseBundleError("release manifest is missing release identity")
    version = str(release.get("version", ""))
    tag = str(release.get("tag", ""))
    commit = str(release.get("commit", ""))
    epoch = release.get("source_date_epoch")
    if not isinstance(epoch, int):
        raise ReleaseBundleError("release source_date_epoch must be an integer")
    _validate_release_identity(version, tag, commit, epoch)
    if release.get("repository") != REPOSITORY:
        raise ReleaseBundleError(f"release repository must exactly equal {REPOSITORY}")
    expected = (
        ("version", version, expected_version),
        ("tag", tag, expected_tag),
        ("commit", commit, expected_commit),
    )
    for label, actual, requested in expected:
        if requested is not None and actual != requested:
            raise ReleaseBundleError(
                f"release {label} mismatch: expected {requested}, got {actual}"
            )


def _verify_artifact_inventory(
    bundle_root: Path,
    manifest: dict[str, Any],
) -> set[str]:
    artifacts = manifest.get("artifacts")
    expected_artifact_count = len(EXPECTED_PYTHON_PROJECTS) * 2 + len(NPM_PROJECTS)
    if not isinstance(artifacts, list) or len(artifacts) != expected_artifact_count:
        raise ReleaseBundleError(
            f"release manifest must describe exactly {expected_artifact_count} artifacts"
        )

    expected_python = {
        (project, kind) for project in EXPECTED_PYTHON_PROJECTS for kind in ("wheel", "sdist")
    }
    actual_python: set[tuple[str, str]] = set()
    npm_projects: list[str] = []
    artifact_paths: set[str] = set()
    release_version = manifest["release"]["version"]
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            raise ReleaseBundleError("release artifact records must be objects")
        relative = _safe_relative_path(artifact.get("path"))
        relative_text = relative.as_posix()
        if relative_text in artifact_paths:
            raise ReleaseBundleError(f"duplicate artifact path: {relative_text}")
        artifact_paths.add(relative_text)
        path = bundle_root.joinpath(*relative.parts)
        if path.is_symlink() or not path.is_file():
            raise ReleaseBundleError(f"missing release artifact: {relative_text}")
        if artifact.get("version") != release_version:
            raise ReleaseBundleError(f"{relative_text}: artifact version does not match release")
        actual_size = path.stat().st_size
        if artifact.get("size") != actual_size:
            raise ReleaseBundleError(
                f"{relative_text}: size mismatch; expected "
                f"{artifact.get('size')}, got {actual_size}"
            )
        actual_digest = _sha256(path)
        if artifact.get("sha256") != actual_digest:
            raise ReleaseBundleError(
                f"{relative_text}: digest mismatch; expected "
                f"{artifact.get('sha256')}, got {actual_digest}"
            )
        ecosystem = artifact.get("ecosystem")
        project = artifact.get("project")
        kind = artifact.get("kind")
        stage = artifact.get("stage")
        if ecosystem == "python":
            identity = (str(project), str(kind))
            actual_python.add(identity)
            if PYTHON_PROJECT_STAGES.get(str(project)) != stage:
                raise ReleaseBundleError(f"{relative_text}: invalid publication stage {stage!r}")
            if relative.parts[0] != "python":
                raise ReleaseBundleError(f"{relative_text}: Python artifact must be under python/")
        elif ecosystem == "npm":
            npm_projects.append(str(project))
            if (
                project not in NPM_PROJECTS
                or kind != "tarball"
                or stage != "npm"
                or relative.parts[0] != "npm"
            ):
                raise ReleaseBundleError(f"{relative_text}: invalid npm artifact identity")
        else:
            raise ReleaseBundleError(f"{relative_text}: unsupported ecosystem {ecosystem!r}")
    if actual_python != expected_python:
        raise ReleaseBundleError("release manifest has an invalid Python artifact set")
    if len(npm_projects) != len(set(npm_projects)):
        raise ReleaseBundleError("release manifest contains duplicate npm projects")
    if set(npm_projects) != set(NPM_PROJECTS):
        raise ReleaseBundleError("release manifest must describe all npm projects")
    return artifact_paths


def _parse_checksums(path: Path) -> dict[str, str]:
    checksums: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ReleaseBundleError(f"unable to read {CHECKSUMS_NAME}") from exc
    for line in lines:
        match = re.fullmatch(r"([0-9a-f]{64})  \*(.+)", line)
        if not match:
            raise ReleaseBundleError(f"invalid checksum line: {line!r}")
        digest, relative = match.groups()
        _safe_relative_path(relative)
        if relative in checksums:
            raise ReleaseBundleError(f"duplicate checksum path: {relative}")
        checksums[relative] = digest
    return checksums


def _verify_checksums(
    bundle_root: Path,
    manifest: dict[str, Any],
    artifact_paths: set[str],
) -> None:
    expected_paths = {
        *artifact_paths,
        MANIFEST_NAME,
        SBOM_NAME,
    }
    checksums = _parse_checksums(bundle_root / CHECKSUMS_NAME)
    if set(checksums) != expected_paths:
        raise ReleaseBundleError("checksum inventory does not exactly match the release bundle")
    for relative, expected_digest in checksums.items():
        actual_digest = _sha256(bundle_root / relative)
        if actual_digest != expected_digest:
            raise ReleaseBundleError(
                f"{relative}: checksum mismatch; expected {expected_digest}, got {actual_digest}"
            )

    try:
        sbom = json.loads((bundle_root / SBOM_NAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseBundleError("release SBOM is invalid") from exc
    try:
        validate_spdx_document(
            sbom,
            required_components=["stackemic", "sqlalchemy", "chokidar"],
            minimum_components=len(artifact_paths),
        )
    except (TypeError, ValueError) as exc:
        raise ReleaseBundleError("release component SBOM is invalid") from exc


def verify_release_bundle(
    bundle_root: Path,
    *,
    expected_version: str | None = None,
    expected_tag: str | None = None,
    expected_commit: str | None = None,
) -> dict[str, Any]:
    bundle_root = bundle_root.resolve()
    manifest = load_manifest(bundle_root / MANIFEST_NAME)
    _expected_manifest_identity(
        manifest,
        expected_version=expected_version,
        expected_tag=expected_tag,
        expected_commit=expected_commit,
    )
    artifact_paths = _verify_artifact_inventory(bundle_root, manifest)
    _verify_checksums(bundle_root, manifest, artifact_paths)

    expected_files = {
        *artifact_paths,
        *_CONTROL_FILES,
    }
    actual_files = {
        path.relative_to(bundle_root).as_posix()
        for path in bundle_root.rglob("*")
        if path.is_file() or path.is_symlink()
    }
    if actual_files != expected_files:
        raise ReleaseBundleError(
            "release bundle contains missing or unexpected files: "
            f"missing={sorted(expected_files - actual_files)}, "
            f"unexpected={sorted(actual_files - expected_files)}"
        )
    return manifest


def create_archive(bundle_root: Path, output: Path) -> Path:
    bundle_root = bundle_root.resolve()
    output = output.resolve()
    if output.exists():
        raise ReleaseBundleError(f"immutable release archive already exists: {output}")
    manifest = verify_release_bundle(bundle_root)
    source_date_epoch = int(manifest["release"]["source_date_epoch"])
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with output.open("xb") as raw:
            with gzip.GzipFile(
                filename="",
                mode="wb",
                fileobj=raw,
                mtime=source_date_epoch,
            ) as compressed:
                with tarfile.open(
                    fileobj=compressed,
                    mode="w|",
                    format=tarfile.PAX_FORMAT,
                ) as archive:
                    for path in sorted(
                        (candidate for candidate in bundle_root.rglob("*") if candidate.is_file()),
                        key=lambda candidate: candidate.relative_to(bundle_root).as_posix(),
                    ):
                        relative = path.relative_to(bundle_root).as_posix()
                        info = tarfile.TarInfo(relative)
                        info.size = path.stat().st_size
                        info.mtime = source_date_epoch
                        info.mode = 0o644
                        info.uid = 0
                        info.gid = 0
                        info.uname = ""
                        info.gname = ""
                        with path.open("rb") as handle:
                            archive.addfile(info, handle)
    except Exception:
        output.unlink(missing_ok=True)
        raise
    return output


def _validate_archive_members(archive_path: Path) -> None:
    compressed_size = archive_path.stat().st_size
    if compressed_size > MAX_ARCHIVE_COMPRESSED_SIZE:
        raise ReleaseBundleError(
            "release archive exceeds the compressed size limit: "
            f"{compressed_size} > {MAX_ARCHIVE_COMPRESSED_SIZE}"
        )

    member_count = 0
    total_size = 0
    names: set[str] = set()
    try:
        with tarfile.open(archive_path, "r:gz") as archive:
            for member in archive:
                member_count += 1
                if member_count > MAX_ARCHIVE_MEMBERS:
                    raise ReleaseBundleError(
                        "release archive exceeds the member count limit: "
                        f"{member_count} > {MAX_ARCHIVE_MEMBERS}"
                    )
                relative = _safe_relative_path(member.name)
                relative_text = relative.as_posix()
                if relative_text in names:
                    raise ReleaseBundleError(
                        f"release archive contains a duplicate member: {member.name}"
                    )
                names.add(relative_text)
                if member.isdir():
                    if member.size != 0:
                        raise ReleaseBundleError(
                            f"release archive directory has non-zero size: {member.name}"
                        )
                    continue
                if not member.isfile():
                    raise ReleaseBundleError(
                        f"release archive contains a non-file member: {member.name}"
                    )
                if member.size < 0 or member.size > MAX_ARCHIVE_MEMBER_SIZE:
                    raise ReleaseBundleError(
                        "release archive exceeds the member size limit: "
                        f"{member.name}={member.size} > {MAX_ARCHIVE_MEMBER_SIZE}"
                    )
                total_size += member.size
                if total_size > MAX_ARCHIVE_TOTAL_SIZE:
                    raise ReleaseBundleError(
                        "release archive exceeds the total size limit: "
                        f"{total_size} > {MAX_ARCHIVE_TOTAL_SIZE}"
                    )
    except (OSError, tarfile.TarError) as exc:
        raise ReleaseBundleError(f"unable to inspect release archive: {archive_path}") from exc


def extract_archive(
    archive_path: Path,
    output: Path,
    *,
    expected_version: str | None = None,
    expected_tag: str | None = None,
    expected_commit: str | None = None,
) -> Path:
    archive_path = archive_path.resolve()
    output = output.resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ReleaseBundleError(f"release extraction directory must be missing or empty: {output}")
    _validate_archive_members(archive_path)
    output.mkdir(parents=True, exist_ok=True)
    try:
        total_written = 0
        with tarfile.open(archive_path, "r:gz") as archive:
            for member in archive:
                relative = _safe_relative_path(member.name)
                target = output.joinpath(*relative.parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    raise ReleaseBundleError(
                        f"release archive contains a non-file member: {member.name}"
                    )
                handle = archive.extractfile(member)
                if handle is None:
                    raise ReleaseBundleError(
                        f"unable to read release archive member: {member.name}"
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                member_written = 0
                with target.open("xb") as destination:
                    while chunk := handle.read(1024 * 1024):
                        member_written += len(chunk)
                        total_written += len(chunk)
                        if (
                            member_written > member.size
                            or member_written > MAX_ARCHIVE_MEMBER_SIZE
                            or total_written > MAX_ARCHIVE_TOTAL_SIZE
                        ):
                            raise ReleaseBundleError(
                                f"release archive expanded beyond declared limits: {member.name}"
                            )
                        destination.write(chunk)
                if member_written != member.size:
                    raise ReleaseBundleError(f"release archive member size mismatch: {member.name}")
        verify_release_bundle(
            output,
            expected_version=expected_version,
            expected_tag=expected_tag,
            expected_commit=expected_commit,
        )
    except Exception:
        for path in sorted(output.rglob("*"), reverse=True):
            if path.is_file() or path.is_symlink():
                path.unlink()
            elif path.is_dir():
                path.rmdir()
        output.rmdir()
        raise
    return output


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Create and verify the immutable Stackemic release bundle."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    create = subparsers.add_parser("create")
    create.add_argument("--bundle-root", type=Path, required=True)
    create.add_argument("--version", required=True)
    create.add_argument("--tag", required=True)
    create.add_argument("--commit", required=True)
    create.add_argument("--component-sbom", type=Path, required=True)
    create.add_argument(
        "--source-date-epoch",
        type=int,
        default=int(os.getenv("SOURCE_DATE_EPOCH", "0")),
    )

    verify = subparsers.add_parser("verify")
    verify.add_argument("--bundle-root", type=Path, required=True)
    verify.add_argument("--expected-version")
    verify.add_argument("--expected-tag")
    verify.add_argument("--expected-commit")

    archive = subparsers.add_parser("archive")
    archive.add_argument("--bundle-root", type=Path, required=True)
    archive.add_argument("--output", type=Path, required=True)

    extract = subparsers.add_parser("extract")
    extract.add_argument("--archive", type=Path, required=True)
    extract.add_argument("--outdir", type=Path, required=True)
    extract.add_argument("--expected-version")
    extract.add_argument("--expected-tag")
    extract.add_argument("--expected-commit")

    reservation = subparsers.add_parser("reservation-state")
    reservation.add_argument("--archive-count", type=int, required=True)
    reservation.add_argument("--digest-count", type=int, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "create":
        create_release_bundle(
            args.bundle_root,
            version=args.version,
            tag=args.tag,
            commit=args.commit,
            component_sbom=args.component_sbom,
            source_date_epoch=args.source_date_epoch,
        )
    elif args.command == "verify":
        verify_release_bundle(
            args.bundle_root,
            expected_version=args.expected_version,
            expected_tag=args.expected_tag,
            expected_commit=args.expected_commit,
        )
    elif args.command == "archive":
        create_archive(args.bundle_root, args.output)
    elif args.command == "extract":
        extract_archive(
            args.archive,
            args.outdir,
            expected_version=args.expected_version,
            expected_tag=args.expected_tag,
            expected_commit=args.expected_commit,
        )
    elif args.command == "reservation-state":
        print(release_reservation_state(args.archive_count, args.digest_count))
    else:  # pragma: no cover
        raise AssertionError(f"unhandled command: {args.command}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
