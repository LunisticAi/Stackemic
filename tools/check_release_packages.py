from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import zipfile
from email.message import Message
from email.parser import BytesParser
from email.policy import default
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

try:
    from tools.client_package_inventory import discover_linked_client_packages
except ModuleNotFoundError as exc:  # direct execution from the tools directory
    if exc.name != "tools":
        raise
    from client_package_inventory import (  # type: ignore[no-redef]  # same function when run from tools/
        discover_linked_client_packages,
    )

import tomllib

ROOT = Path(__file__).resolve().parents[1]

PACKAGE_ROOTS = [
    Path("packages/stackemic"),
    Path("packages/distributions/stackemic"),
    Path("packages/plugins/audit"),
    Path("packages/plugins/auth"),
    Path("packages/plugins/caching"),
    Path("packages/plugins/events"),
    Path("packages/plugins/idempotency"),
    Path("packages/plugins/push"),
    Path("packages/plugins/logging"),
    Path("packages/plugins/middleware"),
    Path("packages/plugins/ratelimit"),
    Path("packages/plugins/soft_delete"),
    Path("packages/plugins/telemetry"),
    Path("packages/plugins/timestamps"),
    Path("packages/orbits/commands"),
    Path("packages/orbits/files"),
    Path("packages/orbits/git"),
    Path("packages/orbits/projects"),
    Path("packages/adapters/lancedb"),
    Path("packages/adapters/sqlite_vectors"),
    Path("packages/adapters/iroh"),
    Path("packages/adapters/webmcp"),
    Path("packages/adapters/starlette"),
    Path("packages/adapters/fastapi"),
    Path("packages/adapters/cli"),
    Path("packages/adapters/fastmcp"),
    Path("packages/adapters/swagger"),
    Path("packages/tooling/language-server"),
    Path("packages/tooling/mcp-server"),
    Path("packages/push-relay"),
]

# Distributions that another workflow releases, so their wheels are not in this release.
# The requirement must accept the version in the source tree.
SEPARATELY_RELEASED = {
    "stackemic-fastmcp-relay": Path("packages/adapters/fastmcp/relay"),
}

REPOSITORY_URL = "https://github.com/LunisticAi/Stackemic"
EXPECTED_URLS = {
    "Homepage": REPOSITORY_URL,
    "Documentation": f"{REPOSITORY_URL}/tree/main/docs",
    "Repository": REPOSITORY_URL,
    "Changelog": f"{REPOSITORY_URL}/blob/main/CHANGELOG.md",
    "Issues": f"{REPOSITORY_URL}/issues",
}
REQUIRED_URLS = set(EXPECTED_URLS)
LICENSE_CLASSIFIER_PREFIX = "License ::"
STANDARD_LICENSE = ("MPL-2.0", ("LICENSE",))
# A package that also holds the files of another project names the license of those files.
LICENSE_EXCEPTIONS = {
    "stackemic-swagger": (
        "MPL-2.0 AND Apache-2.0",
        ("LICENSE", "src/assets/LICENSE", "src/assets/NOTICE"),
    ),
}
SUPPORTED_PYTHON_VERSIONS = ("3.11", "3.12", "3.13", "3.14")
SUPPORTED_PYTHON_CLASSIFIERS = {
    f"Programming Language :: Python :: {version}" for version in SUPPORTED_PYTHON_VERSIONS
}
COORDINATED_EXACT_INTERNAL_PROJECTS = {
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
}


def _requirement_has_bounded_range(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        requirement = Requirement(value)
    except InvalidRequirement:
        return False
    if requirement.url is not None:
        return False
    operators = {specifier.operator for specifier in requirement.specifier}
    if canonicalize_name(requirement.name) in COORDINATED_EXACT_INTERNAL_PROJECTS and operators == {
        "=="
    }:
        return True
    return (
        ">=" in operators
        and bool({"<", "<="} & operators)
        and not bool({"==", "===", "~="} & operators)
    )


def _check_publish_requirements(
    package_root: Path,
    project: dict[str, Any],
) -> list[str]:
    errors: list[str] = []
    sections: list[tuple[str, object]] = [
        ("project.dependencies", project.get("dependencies") or [])
    ]
    optional_dependencies = project.get("optional-dependencies") or {}
    if not isinstance(optional_dependencies, dict):
        errors.append(f"{package_root}: project.optional-dependencies must be a table")
    else:
        sections.extend(
            (f"project.optional-dependencies.{group}", requirements)
            for group, requirements in optional_dependencies.items()
        )
    for section, requirements in sections:
        if not isinstance(requirements, list):
            errors.append(f"{package_root}: {section} must be a list")
            continue
        for requirement in requirements:
            if not _requirement_has_bounded_range(requirement):
                errors.append(
                    f"{package_root}: {section} requirement must use a bounded "
                    f">= and < range: {requirement}"
                )
    return errors


def _load_pyproject(package_root: Path) -> dict[str, Any]:
    pyproject = ROOT / package_root / "pyproject.toml"
    if not pyproject.exists():
        raise ValueError(f"missing pyproject.toml: {package_root}")
    with pyproject.open("rb") as handle:
        return tomllib.load(handle)


def _check_metadata(package_root: Path) -> list[str]:
    data = _load_pyproject(package_root)
    project = data.get("project", {})
    errors: list[str] = []
    errors.extend(_check_publish_requirements(package_root, project))
    build_requires = data.get("build-system", {}).get("requires") or []
    supports_pep_639 = any(
        (match := re.match(r"^setuptools\s*>=\s*(\d+)", str(requirement)))
        and int(match.group(1)) >= 77
        for requirement in build_requires
    )
    if not supports_pep_639:
        errors.append(f"{package_root}: build-system.requires must include setuptools>=77")
    for key in ("name", "version", "description", "requires-python"):
        if not str(project.get(key, "")).strip():
            errors.append(f"{package_root}: project.{key} is required")
    readme = project.get("readme")
    if not isinstance(readme, str) or not readme.strip():
        errors.append(f"{package_root}: project.readme is required")
    else:
        package_dir = (ROOT / package_root).resolve()
        readme_path = (package_dir / readme).resolve()
        try:
            readme_path.relative_to(package_dir)
        except ValueError:
            errors.append(f"{package_root}: project.readme must point to a file inside the package")
        else:
            if not readme_path.is_file():
                errors.append(f"{package_root}: project.readme file does not exist: {readme}")
    authors = project.get("authors") or []
    if not authors:
        errors.append(f"{package_root}: project.authors is required")
    elif any(
        not isinstance(author, dict) or not str(author.get("name", "")).strip()
        for author in authors
    ):
        errors.append(f"{package_root}: project.authors entries require a name")
    expression, expected_files = LICENSE_EXCEPTIONS.get(str(project.get("name")), STANDARD_LICENSE)
    license_value = project.get("license")
    if not license_value:
        errors.append(f"{package_root}: project.license is required")
    elif not isinstance(license_value, str) or license_value.strip() != expression:
        errors.append(f"{package_root}: project.license must use the SPDX string {expression}")
    license_files = project.get("license-files")
    if license_files != list(expected_files):
        errors.append(
            f"{package_root}: project.license-files must contain only {', '.join(expected_files)}"
        )
    for name in expected_files[1:]:
        if not (ROOT / package_root / name).is_file():
            errors.append(f"{package_root}: the license file {name} does not exist")
    canonical_license = ROOT / "LICENSE"
    package_license = ROOT / package_root / "LICENSE"
    if not canonical_license.is_file():
        errors.append("repository LICENSE is missing")
    elif not package_license.is_file():
        errors.append(f"{package_root}: LICENSE file does not exist")
    elif package_license.read_bytes() != canonical_license.read_bytes():
        errors.append(f"{package_root}: LICENSE must match the repository LICENSE")
    classifiers = project.get("classifiers") or []
    if not classifiers:
        errors.append(f"{package_root}: project.classifiers is required")
    else:
        classifier_values = {str(classifier) for classifier in classifiers}
        if any(
            classifier.startswith(LICENSE_CLASSIFIER_PREFIX) for classifier in classifier_values
        ):
            errors.append(
                f"{package_root}: project.classifiers must not include deprecated "
                "license classifiers"
            )
        python_classifiers = {
            classifier
            for classifier in classifier_values
            if classifier.startswith("Programming Language :: Python :: 3.")
        }
        if python_classifiers != SUPPORTED_PYTHON_CLASSIFIERS:
            errors.append(
                f"{package_root}: Python classifiers must be exactly "
                f"{', '.join(SUPPORTED_PYTHON_VERSIONS)}"
            )
    keywords = project.get("keywords") or []
    if not isinstance(keywords, list) or not any(str(keyword).strip() for keyword in keywords):
        errors.append(f"{package_root}: project.keywords is required")
    urls = project.get("urls") or {}
    missing_urls = sorted(REQUIRED_URLS - set(urls))
    if missing_urls:
        errors.append(f"{package_root}: missing project.urls entries: {', '.join(missing_urls)}")
    for name in sorted(REQUIRED_URLS & set(urls)):
        value = str(urls[name]).strip()
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.netloc:
            errors.append(f"{package_root}: project.urls.{name} must be a valid HTTPS URL")
        elif value != EXPECTED_URLS[name]:
            errors.append(f"{package_root}: project.urls.{name} must be {EXPECTED_URLS[name]}")
    return errors


def check_metadata() -> None:
    failures: list[str] = []
    for package_root in PACKAGE_ROOTS:
        failures.extend(_check_metadata(package_root))
    for linked in discover_linked_client_packages(ROOT):
        if not (linked.package_root / "package-lock.json").is_file():
            failures.append(f"{linked.package_root}: package-lock.json is required")
        if not (linked.package_root / "README.md").is_file():
            failures.append(f"{linked.package_root}: README.md is required")
        if not (linked.package_root / "LICENSE").is_file():
            failures.append(f"{linked.package_root}: LICENSE is required")
    if failures:
        for failure in failures:
            print(failure, file=sys.stderr)
        raise SystemExit(1)


def _check_core_metadata(metadata: str, artifact: Path) -> list[str]:
    lines = set(metadata.splitlines())
    errors: list[str] = []
    name = next((line[6:] for line in metadata.splitlines() if line.startswith("Name: ")), "")
    expression, license_files = LICENSE_EXCEPTIONS.get(name, STANDARD_LICENSE)
    for expected in (
        f"License-Expression: {expression}",
        *(f"License-File: {file}" for file in license_files),
    ):
        if expected not in lines:
            errors.append(f"{artifact}: missing {expected}")
    return errors


# The migration modules that the core wheel must ship: the upgrade command, the packaged Alembic
# environment, and every framework revision.
CORE_WHEEL_MIGRATION_FILES = frozenset(
    {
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
    }
)


def _check_wheel(artifact: Path, expected_license: bytes) -> list[str]:
    errors: list[str] = []
    with zipfile.ZipFile(artifact) as archive:
        names = archive.namelist()
        license_members = [name for name in names if name.endswith(".dist-info/licenses/LICENSE")]
        metadata_members = [name for name in names if name.endswith(".dist-info/METADATA")]
        if len(license_members) != 1:
            errors.append(f"{artifact}: wheel must contain one packaged LICENSE")
        elif archive.read(license_members[0]) != expected_license:
            errors.append(f"{artifact}: packaged LICENSE does not match repository")
        if len(metadata_members) != 1:
            errors.append(f"{artifact}: wheel must contain one METADATA file")
        else:
            metadata = archive.read(metadata_members[0]).decode("utf-8")
            errors.extend(_check_core_metadata(metadata, artifact))
            metadata_lines = set(metadata.splitlines())
            if "Name: stackemic-core" in metadata_lines:
                forbidden = [
                    name
                    for name in names
                    if name.startswith("stackemic/migrations/")
                    or name.startswith("stackemic/tooling/migrations/lifecycle/")
                    or name == "stackemic/tooling/migrations/alembic.py"
                ]
                missing = sorted(CORE_WHEEL_MIGRATION_FILES - set(names))
                if forbidden:
                    errors.append(
                        f"{artifact}: core wheel contains removed migration modules: "
                        + ", ".join(sorted(forbidden))
                    )
                if missing:
                    errors.append(
                        f"{artifact}: core wheel is missing canonical migration modules: "
                        + ", ".join(missing)
                    )
            elif "Name: stackemic" in metadata_lines:
                payload_members = [name for name in names if ".dist-info/" not in name]
                if payload_members:
                    errors.append(
                        f"{artifact}: installation metadata wheel must not contain Python code: "
                        + ", ".join(sorted(payload_members))
                    )
    return errors


def _check_sdist(artifact: Path, expected_license: bytes) -> list[str]:
    errors: list[str] = []
    with tarfile.open(artifact, mode="r:gz") as archive:
        members = archive.getmembers()
        license_members = [
            member
            for member in members
            if member.isfile()
            and len(Path(member.name).parts) == 2
            and Path(member.name).name == "LICENSE"
        ]
        metadata_members = [
            member
            for member in members
            if member.isfile()
            and len(Path(member.name).parts) == 2
            and Path(member.name).name == "PKG-INFO"
        ]
        if len(license_members) != 1:
            errors.append(f"{artifact}: sdist must contain one packaged LICENSE")
        else:
            license_handle = archive.extractfile(license_members[0])
            if license_handle is None or license_handle.read() != expected_license:
                errors.append(f"{artifact}: packaged LICENSE does not match repository")
        if len(metadata_members) != 1:
            errors.append(f"{artifact}: sdist must contain one PKG-INFO file")
        else:
            metadata_handle = archive.extractfile(metadata_members[0])
            if metadata_handle is None:
                errors.append(f"{artifact}: unable to read PKG-INFO")
            else:
                metadata = metadata_handle.read().decode("utf-8")
                errors.extend(_check_core_metadata(metadata, artifact))
    return errors


def _read_wheel_metadata(artifact: Path) -> Message:
    with zipfile.ZipFile(artifact) as archive:
        metadata_members = [
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        ]
        if len(metadata_members) != 1:
            raise ValueError("wheel must contain one METADATA file")
        return BytesParser(policy=default).parsebytes(archive.read(metadata_members[0]))


def _read_sdist_metadata(artifact: Path) -> Message:
    with tarfile.open(artifact, mode="r:gz") as archive:
        metadata_members = [
            member
            for member in archive.getmembers()
            if member.isfile()
            and len(Path(member.name).parts) == 2
            and Path(member.name).name == "PKG-INFO"
        ]
        if len(metadata_members) != 1:
            raise ValueError("sdist must contain one PKG-INFO file")
        handle = archive.extractfile(metadata_members[0])
        if handle is None:
            raise ValueError("unable to read PKG-INFO")
        return BytesParser(policy=default).parsebytes(handle.read())


def _expected_distributions() -> dict[str, tuple[str, Version]]:
    expected: dict[str, tuple[str, Version]] = {}
    for package_root in PACKAGE_ROOTS:
        project = _load_pyproject(package_root).get("project", {})
        display_name = str(project.get("name", "")).strip()
        version_text = str(project.get("version", "")).strip()
        canonical_name = canonicalize_name(display_name)
        try:
            version = Version(version_text)
        except InvalidVersion as exc:
            raise ValueError(f"{package_root}: invalid project version {version_text!r}") from exc
        if canonical_name in expected:
            raise ValueError(f"duplicate release distribution metadata for {canonical_name}")
        expected[canonical_name] = (display_name, version)
    return expected


def _collect_artifact_metadata(
    artifacts: list[Path],
    *,
    kind: str,
) -> tuple[dict[str, list[tuple[Path, Version, Message]]], list[str]]:
    records: dict[str, list[tuple[Path, Version, Message]]] = {}
    errors: list[str] = []
    reader = _read_wheel_metadata if kind == "wheel" else _read_sdist_metadata
    for artifact in artifacts:
        try:
            metadata_value = reader(artifact)
        except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as exc:
            errors.append(f"{artifact}: {exc}")
            continue
        name = str(metadata_value.get("Name", "")).strip()
        version_text = str(metadata_value.get("Version", "")).strip()
        if not name:
            errors.append(f"{artifact}: missing metadata Name")
            continue
        try:
            version = Version(version_text)
        except InvalidVersion:
            errors.append(f"{artifact}: invalid metadata Version {version_text!r}")
            continue
        records.setdefault(canonicalize_name(name), []).append((artifact, version, metadata_value))
    return records, errors


def _validate_artifact_identities(
    *,
    expected: dict[str, tuple[str, Version]],
    wheel_records: dict[str, list[tuple[Path, Version, Message]]],
    sdist_records: dict[str, list[tuple[Path, Version, Message]]],
) -> list[str]:
    errors: list[str] = []
    expected_names = set(expected)
    for kind, records in (("wheel", wheel_records), ("sdist", sdist_records)):
        for name in sorted(expected_names):
            matches = records.get(name, [])
            if not matches:
                errors.append(f"missing {kind} for {name}")
                continue
            if len(matches) > 1:
                errors.append(f"duplicate {kind} for {name}")
                continue
            actual_version = matches[0][1]
            expected_version = expected[name][1]
            if actual_version != expected_version:
                errors.append(
                    f"{kind} for {name} has version {actual_version}; expected {expected_version}"
                )
        for name in sorted(set(records) - expected_names):
            errors.append(f"unexpected {kind} distribution {name}")
    return errors


def _source_version(package_root: Path) -> Version:
    with (ROOT / package_root / "pyproject.toml").open("rb") as handle:
        return Version(tomllib.load(handle)["project"]["version"])


def _build_dependency_closure_report(
    *,
    expected: dict[str, tuple[str, Version]],
    wheel_records: dict[str, list[tuple[Path, Version, Message]]],
    sdist_records: dict[str, list[tuple[Path, Version, Message]]],
) -> tuple[dict[str, object], list[str]]:
    errors: list[str] = []
    edges: list[dict[str, object]] = []
    for source in sorted(expected):
        source_records = wheel_records.get(source, [])
        if len(source_records) != 1:
            continue
        metadata_value = source_records[0][2]
        for raw_requirement in metadata_value.get_all("Requires-Dist", []):
            try:
                requirement = Requirement(raw_requirement)
            except InvalidRequirement:
                errors.append(f"{source}: invalid built requirement {raw_requirement!r}")
                continue
            target = canonicalize_name(requirement.name)
            is_internal = (
                target in expected or target == "stackemic" or target.startswith("stackemic-")
            )
            if not is_internal:
                continue
            if not _requirement_has_bounded_range(raw_requirement):
                errors.append(
                    f"{source}: internal requirement must use a bounded >= and < "
                    f"range: {raw_requirement}"
                )
                continue
            if target in SEPARATELY_RELEASED:
                target_version = _source_version(SEPARATELY_RELEASED[target])
            else:
                target_records = wheel_records.get(target, [])
                if len(target_records) != 1:
                    errors.append(
                        f"{source}: internal requirement {requirement} has no matching "
                        f"wheel for {target}"
                    )
                    continue
                target_version = target_records[0][1]
            if not requirement.specifier.contains(target_version, prereleases=True):
                errors.append(
                    f"{source}: internal requirement {requirement} does not satisfy "
                    f"{target}=={target_version}"
                )
                continue
            edges.append(
                {
                    "source": source,
                    "target": target,
                    "target_version": str(target_version),
                    "requirement": str(requirement),
                    "marker": str(requirement.marker) if requirement.marker is not None else None,
                }
            )
    distributions: list[dict[str, str]] = []
    for name in sorted(expected):
        wheels = wheel_records.get(name, [])
        sdists = sdist_records.get(name, [])
        if len(wheels) != 1 or len(sdists) != 1:
            continue
        distributions.append(
            {
                "name": name,
                "version": str(expected[name][1]),
                "wheel": wheels[0][0].name,
                "sdist": sdists[0][0].name,
            }
        )
    edges.sort(
        key=lambda edge: (
            str(edge["source"]),
            str(edge["target"]),
            str(edge["requirement"]),
        )
    )
    return (
        {
            "schema_version": 1,
            "distributions": distributions,
            "internal_edges": edges,
        },
        errors,
    )


def check_distribution_artifacts(
    outdir: Path,
    *,
    report_path: Path | None = None,
) -> dict[str, object]:
    resolved_outdir = outdir.resolve()
    if report_path is not None and report_path.resolve().is_relative_to(resolved_outdir):
        raise ValueError("dependency closure report must be outside the distribution directory")
    expected_count = len(PACKAGE_ROOTS)
    wheels = sorted(outdir.glob("*.whl"))
    sdists = sorted(outdir.glob("*.tar.gz"))
    errors: list[str] = []
    if len(wheels) != expected_count:
        errors.append(f"{outdir}: expected {expected_count} wheels, found {len(wheels)}")
    if len(sdists) != expected_count:
        errors.append(f"{outdir}: expected {expected_count} sdists, found {len(sdists)}")
    expected_license = (ROOT / "LICENSE").read_bytes()
    for artifact in wheels:
        errors.extend(_check_wheel(artifact, expected_license))
    for artifact in sdists:
        errors.extend(_check_sdist(artifact, expected_license))
    expected = _expected_distributions()
    wheel_records, wheel_metadata_errors = _collect_artifact_metadata(
        wheels,
        kind="wheel",
    )
    sdist_records, sdist_metadata_errors = _collect_artifact_metadata(
        sdists,
        kind="sdist",
    )
    errors.extend(wheel_metadata_errors)
    errors.extend(sdist_metadata_errors)
    errors.extend(
        _validate_artifact_identities(
            expected=expected,
            wheel_records=wheel_records,
            sdist_records=sdist_records,
        )
    )
    report, closure_errors = _build_dependency_closure_report(
        expected=expected,
        wheel_records=wheel_records,
        sdist_records=sdist_records,
    )
    errors.extend(closure_errors)
    if errors:
        raise RuntimeError("\n".join(errors))
    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    return report


def _clean_package_build_directory(package_root: Path) -> None:
    project = (ROOT / package_root).resolve()
    try:
        project.relative_to(ROOT.resolve())
    except ValueError as exc:
        raise ValueError(f"unsafe package root: {project}") from exc
    if not (project / "pyproject.toml").is_file():
        raise ValueError(f"package root has no pyproject.toml: {project}")
    build_directory = project / "build"
    if not os.path.lexists(build_directory):
        return
    build_stat = os.lstat(build_directory)
    if stat.S_ISLNK(build_stat.st_mode) or not stat.S_ISDIR(build_stat.st_mode):
        raise ValueError(f"unsafe package build directory: {build_directory}")
    shutil.rmtree(build_directory)


def build_packages(
    outdir: Path,
    *,
    report_path: Path | None = None,
) -> None:
    root = ROOT.resolve()
    resolved_outdir = outdir.resolve()
    if root == resolved_outdir or root.is_relative_to(resolved_outdir):
        raise ValueError(f"unsafe release output directory: {resolved_outdir}")
    release_roots = (root / "dist", root / "dist-release")
    if resolved_outdir.is_relative_to(root):
        if not any(resolved_outdir.is_relative_to(release_root) for release_root in release_roots):
            raise ValueError(
                "release output directory inside the repository must be under "
                f"one of: {', '.join(str(path) for path in release_roots)}"
            )
    if resolved_outdir.exists():
        if any(resolved_outdir.is_relative_to(release_root) for release_root in release_roots):
            shutil.rmtree(resolved_outdir)
        elif not resolved_outdir.is_dir() or any(resolved_outdir.iterdir()):
            raise ValueError(
                f"external release output directory must be missing or empty: {resolved_outdir}"
            )
    resolved_outdir.mkdir(parents=True, exist_ok=True)
    for package_root in PACKAGE_ROOTS:
        _clean_package_build_directory(package_root)
        subprocess.run(
            [
                sys.executable,
                "-m",
                "build",
                str(ROOT / package_root),
                "--outdir",
                str(resolved_outdir),
                "--no-isolation",
            ],
            cwd=ROOT,
            check=True,
        )
    check_distribution_artifacts(resolved_outdir, report_path=report_path)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate and build Stackemic release packages.")
    parser.add_argument("--metadata-only", action="store_true", help="Only validate metadata.")
    parser.add_argument(
        "--outdir", default="dist", help="Output directory for built distributions."
    )
    parser.add_argument(
        "--report",
        default="build/release/dependency-closure.json",
        help="Machine-readable dependency closure report outside the publish directory.",
    )
    args = parser.parse_args()

    check_metadata()
    if args.metadata_only:
        return 0
    build_packages(
        Path(args.outdir).resolve(),
        report_path=Path(args.report).resolve(),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
