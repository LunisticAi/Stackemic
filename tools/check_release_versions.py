from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

try:
    from tools.client_package_inventory import discover_linked_client_packages
except ModuleNotFoundError as exc:  # direct execution from the tools directory
    if exc.name != "tools":
        raise
    from client_package_inventory import (  # type: ignore[no-redef]  # same function when run from tools/
        discover_linked_client_packages,
    )
try:
    from tools.sync_release_versions import documentation_text
except ModuleNotFoundError as exc:
    if exc.name != "tools":
        raise
    from sync_release_versions import (  # type: ignore[no-redef]  # same function when run from tools/
        documentation_text,
    )

import tomllib

ROOT = Path(__file__).resolve().parents[1]
# DocsDoc writes one file per version. release.yml publishes it as the text of the GitHub Release.
RELEASE_NOTES = ROOT / "docs/changelog/releases"
LINKED_CLIENT_PACKAGES = discover_linked_client_packages(ROOT)

PYTHON_VERSION_FILES = (
    "packages/stackemic/pyproject.toml",
    "packages/distributions/stackemic/pyproject.toml",
    "packages/adapters/cli/pyproject.toml",
    "packages/adapters/fastapi/pyproject.toml",
    "packages/adapters/fastmcp/pyproject.toml",
    "packages/adapters/starlette/pyproject.toml",
    "packages/adapters/swagger/pyproject.toml",
    "packages/plugins/audit/pyproject.toml",
    "packages/plugins/auth/pyproject.toml",
    "packages/plugins/caching/pyproject.toml",
    "packages/plugins/events/pyproject.toml",
    "packages/plugins/idempotency/pyproject.toml",
    "packages/plugins/push/pyproject.toml",
    "packages/plugins/logging/pyproject.toml",
    "packages/plugins/middleware/pyproject.toml",
    "packages/plugins/ratelimit/pyproject.toml",
    "packages/adapters/lancedb/pyproject.toml",
    "packages/adapters/sqlite_vectors/pyproject.toml",
    "packages/adapters/iroh/pyproject.toml",
    "packages/adapters/webmcp/pyproject.toml",
    "packages/plugins/soft_delete/pyproject.toml",
    "packages/plugins/telemetry/pyproject.toml",
    "packages/plugins/timestamps/pyproject.toml",
    "packages/orbits/commands/pyproject.toml",
    "packages/orbits/files/pyproject.toml",
    "packages/orbits/git/pyproject.toml",
    "packages/orbits/projects/pyproject.toml",
    "packages/push-relay/pyproject.toml",
    "packages/tooling/language-server/pyproject.toml",
    "packages/tooling/mcp-server/pyproject.toml",
)

JSON_VERSION_FILES = (
    "packages/clients/typescript/package.json",
    "packages/clients/typescript/package-lock.json",
    *(
        path.as_posix()
        for package in LINKED_CLIENT_PACKAGES
        for path in (
            package.package_root.relative_to(ROOT) / "package.json",
            package.package_root.relative_to(ROOT) / "package-lock.json",
        )
    ),
    "packages/clients/plugins/tanstack/package.json",
    "packages/clients/plugins/tanstack/package-lock.json",
    "packages/apps/devtools/package.json",
    "packages/apps/devtools/package-lock.json",
    "packages/apps/vscode/package.json",
    "packages/apps/vscode/package-lock.json",
)
DEVTOOLS_CLI_VERSION_FILE = "packages/apps/devtools/src/server/version.ts"


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _version_from_source(path: Path) -> str:
    match = re.search(
        r'^__version__\s*=\s*"([^"]+)"\s*$',
        _read_text(path),
        re.M,
    )
    if not match:
        raise ValueError(f"Unable to read version from {path}")
    return match.group(1)


def _version_from_pyproject(path: Path) -> str:
    with path.open("rb") as handle:
        data = tomllib.load(handle)  # type: ignore[arg-type]
    return str(data["project"]["version"])


def _version_from_package_json(path: Path) -> str:
    return str(json.loads(_read_text(path))["version"])


def _package_lock_root_version(path: Path) -> str:
    return str(json.loads(_read_text(path))["packages"][""]["version"])


def _package_lock_version(path: Path, package_key: str) -> str:
    return str(json.loads(_read_text(path))["packages"][package_key]["version"])


def _package_lock_key(path: Path, package_name: str) -> str:
    packages = json.loads(_read_text(path)).get("packages", {})
    matches = [
        key
        for key, package in packages.items()
        if key and isinstance(package, dict) and package.get("name") == package_name
    ]
    if len(matches) != 1:
        raise ValueError(f"{path}: expected one local {package_name} package entry")
    return str(matches[0])


def check_devtools_cli_version(package_version: str, source: str) -> list[str]:
    match = re.search(r"DEVTOOLS_VERSION\s*=\s*['\"]([^'\"]+)['\"]", source)
    if match is None:
        if (
            re.search(r"DEVTOOLS_VERSION\s*=\s*readPackageVersion\(\)", source)
            and "package.json" in source
            and "metadata.version" in source
        ):
            return []
        return ["DevTools CLI version constant is missing"]
    cli_version = match.group(1)
    if cli_version != package_version:
        return [
            f"DevTools CLI version {cli_version} does not match package version {package_version}"
        ]
    return []


# Distributions with their own version line and release workflow. The native relay
# ships from .github/workflows/relay-release.yml, and the adapter accepts a major range.
OWN_RELEASE_LINES = frozenset({"stackemic-fastmcp-relay"})


def _incompatible_internal_requirements(path: Path, version: str) -> list[str]:
    with path.open("rb") as handle:
        project = tomllib.load(handle)["project"]  # type: ignore[arg-type]
    requirements = list(project.get("dependencies") or [])
    for group in (project.get("optional-dependencies") or {}).values():
        requirements.extend(group)
    parsed_version = Version(version)
    expected = SpecifierSet(
        f">={parsed_version.major}.{parsed_version.minor},"
        f"<{parsed_version.major}.{parsed_version.minor + 1}"
    )
    exact_release = SpecifierSet(f"=={parsed_version}")
    incompatible: list[str] = []
    for raw_requirement in requirements:
        requirement = Requirement(str(raw_requirement))
        name = canonicalize_name(requirement.name)
        is_internal = (
            name == "stackemic" or name.startswith("stackemic-")
        ) and name not in OWN_RELEASE_LINES
        if is_internal and (
            requirement.url is not None or requirement.specifier not in {expected, exact_release}
        ):
            incompatible.append(str(requirement))
    return incompatible


def _workspace_lock_versions(path: Path) -> dict[str, str]:
    """Versions of this repository's packages in uv.lock: editable sources inside it. An
    editable path that leaves the repository (for example ``../setmyvibe``) is a local
    dependency with its own version."""
    with path.open("rb") as handle:
        data = tomllib.load(handle)  # type: ignore[arg-type]
    return {
        str(package["name"]): str(package["version"])
        for package in data["package"]
        if "editable" in package.get("source", {})
        and ".." not in Path(str(package["source"]["editable"])).parts
        and package["name"] not in OWN_RELEASE_LINES
    }


def _outdated_documentation_requirements(version: str) -> list[str]:
    """The documentation modules that name another release line of a Stackemic package."""
    return [
        path.relative_to(ROOT).as_posix()
        for path in sorted((ROOT / "packages").glob("*/*/src/documentation.py"))
        if documentation_text(text := _read_text(path), version) != text
    ]


def main() -> int:
    source_version = _version_from_source(ROOT / "packages/stackemic/src/stackemic/version.py")

    # GitHub also sets GITHUB_REF_NAME for a branch and for a pull request.
    on_tag = os.getenv("GITHUB_REF_TYPE") == "tag"
    tag = os.getenv("RELEASE_TAG") or (os.getenv("GITHUB_REF_NAME") if on_tag else None)
    if tag:
        normalized_tag = tag[1:] if tag.startswith("v") else tag
        if normalized_tag != source_version:
            print(
                f"version mismatch: tag={normalized_tag} source={source_version}", file=sys.stderr
            )
            return 1
        notes = RELEASE_NOTES / f"{source_version}.md"
        if not notes.is_file():
            print(f"the release tag has no release notes: {notes}", file=sys.stderr)
            return 1

    versions: dict[str, str] = {
        "stackemic.src.stackemic.version": source_version,
        "version.txt": _read_text(ROOT / "version.txt").strip(),
    }
    versions.update({path: _version_from_pyproject(ROOT / path) for path in PYTHON_VERSION_FILES})
    versions.update({path: _version_from_package_json(ROOT / path) for path in JSON_VERSION_FILES})
    cli_version_path = ROOT / DEVTOOLS_CLI_VERSION_FILE
    if cli_version_path.is_file():
        devtools_version = _version_from_package_json(ROOT / "packages/apps/devtools/package.json")
        cli_failures = check_devtools_cli_version(devtools_version, _read_text(cli_version_path))
        if cli_failures:
            for failure in cli_failures:
                print(failure, file=sys.stderr)
            return 1
    versions.update(
        {
            f"{path}:packages-root": _package_lock_root_version(ROOT / path)
            for path in JSON_VERSION_FILES
            if path.endswith("package-lock.json")
        }
    )
    base_lock = ROOT / "packages/clients/typescript/package-lock.json"
    for package in LINKED_CLIENT_PACKAGES:
        local_key = _package_lock_key(base_lock, package.name)
        versions[f"{base_lock.relative_to(ROOT).as_posix()}:{package.name}"] = (
            _package_lock_version(
                base_lock,
                local_key,
            )
        )
    versions["packages/apps/devtools/package-lock.json:local-typescript"] = _package_lock_version(
        ROOT / "packages/apps/devtools/package-lock.json",
        "../../clients/typescript",
    )
    for package in LINKED_CLIENT_PACKAGES:
        lock_relative = package.package_root.relative_to(ROOT) / "package-lock.json"
        lock_path = ROOT / lock_relative
        local_key = _package_lock_key(lock_path, "@stackemic/typescript")
        versions[f"{lock_relative.as_posix()}:local-typescript"] = _package_lock_version(
            lock_path,
            local_key,
        )
    versions.update(
        {
            f"uv.lock:{name}": version
            for name, version in _workspace_lock_versions(ROOT / "uv.lock").items()
        }
    )
    if len(set(versions.values())) != 1:
        print("version mismatch:", file=sys.stderr)
        for name, version in versions.items():
            print(f"  {name}={version}", file=sys.stderr)
        return 1

    incompatible = {
        path: requirements
        for path in PYTHON_VERSION_FILES
        if (
            requirements := _incompatible_internal_requirements(
                ROOT / path,
                source_version,
            )
        )
    }
    if incompatible:
        release_version = Version(source_version)
        release_line = (
            f">={release_version.major}.{release_version.minor},"
            f"<{release_version.major}.{release_version.minor + 1}"
        )
        print(
            f"internal requirements must use exact release line {release_line}:",
            file=sys.stderr,
        )
        for path, requirements in incompatible.items():
            for requirement in requirements:
                print(f"  {path}: {requirement}", file=sys.stderr)
        return 1

    outdated = _outdated_documentation_requirements(source_version)
    if outdated:
        print("run tools/sync_release_versions.py; another release line is in:", file=sys.stderr)
        for path in outdated:
            print(f"  {path}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
