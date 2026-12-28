"""Build declared local uv sources into wheels for an isolated tool environment."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

# `uv export` writes a local source as `[-e ]<path>`, and adds ` ; <marker>` when the
# source applies only to some environments. A ";" without whitespace before it stays in the path.
_LOCAL_SOURCE_PREFIXES = ("./", "../", ".\\", "..\\")
_MARKER_SEPARATOR = re.compile(r"\s+;")


@dataclass(frozen=True)
class InstallSources:
    local_wheels: tuple[Path, ...]
    requirements: Path | None


def _manifest(project: Path) -> dict:
    return tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))


def _workspace(project: Path) -> tuple[Path, dict]:
    for parent in (project, *project.parents):
        manifest = parent / "pyproject.toml"
        if manifest.is_file():
            data = _manifest(parent)
            if "workspace" in data.get("tool", {}).get("uv", {}):
                return parent, data
    return project, _manifest(project)


def build_clean_wheel(
    directory: Path,
    output: Path,
    run: Callable[..., subprocess.CompletedProcess[str]],
) -> subprocess.CompletedProcess[str]:
    """Build the wheel of one local source into `output`.

    `uv build` without `--wheel` builds an sdist and then the wheel from that sdist in a
    clean folder, so a setuptools `build/` folder left in the source tree never reaches the
    wheel. Only the wheel is kept: the sdist stays in the scratch folder.
    """
    with tempfile.TemporaryDirectory(dir=output) as scratch:
        result = run(
            ["uv", "build", "--out-dir", scratch, str(directory)],
            capture_output=True,
            text=True,
            check=False,
        )
        if not result.returncode:
            for wheel in Path(scratch).glob("*.whl"):
                wheel.replace(output / wheel.name)
    return result


def build_local_dependency_wheels(
    project: Path,
    output: Path,
    *,
    extras: tuple[str, ...] = (),
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[Path, ...]:
    """Only source names explicitly declared as uv path/workspace dependencies are local."""
    root, root_data = _workspace(project)
    workspace: dict[str, Path] = {}
    for pattern in root_data.get("tool", {}).get("uv", {}).get("workspace", {}).get("members", []):
        for member in root.glob(pattern):
            if (member / "pyproject.toml").is_file():
                metadata = _manifest(member).get("project", {})
                if "name" in metadata:
                    workspace[canonicalize_name(metadata["name"])] = member
    output.mkdir(parents=True, exist_ok=True)
    pending = [project]
    built: dict[str, Path] = {}
    visited: set[Path] = set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        data = _manifest(current)
        root_sources = root_data.get("tool", {}).get("uv", {}).get("sources", {})
        project_sources = data.get("tool", {}).get("uv", {}).get("sources", {})
        sources = {canonicalize_name(name): (source, root) for name, source in root_sources.items()}
        sources.update(
            {canonicalize_name(name): (source, current) for name, source in project_sources.items()}
        )
        declared = list(data.get("project", {}).get("dependencies", []))
        if current == project:
            optional = {
                canonicalize_name(name): items
                for name, items in data.get("project", {}).get("optional-dependencies", {}).items()
            }
            for extra in extras:
                declared.extend(optional.get(extra, ()))
        for raw in declared:
            requirement = Requirement(raw)
            if requirement.marker and not requirement.marker.evaluate({"extra": ""}):
                continue
            name = canonicalize_name(requirement.name)
            selected = sources.get(name)
            if selected is None:
                continue
            source, base = selected
            if not isinstance(source, dict):
                continue
            if source.get("workspace") is True:
                directory = workspace.get(name)
            elif isinstance(source.get("path"), str):
                directory = (base / source["path"]).resolve()
            else:
                continue
            if (
                directory is None
                or not (directory / "pyproject.toml").is_file()
                or directory.is_symlink()
            ):
                raise ValueError(f"Local source for '{name}' is unavailable.")
            identity = _manifest(directory).get("project", {})
            version = identity.get("version")
            if (
                canonicalize_name(identity.get("name", "")) != name
                or not version
                or Version(version) not in requirement.specifier
            ):
                raise ValueError(f"Local source for '{name}' does not satisfy {raw}.")
            if name in built:
                if parse_wheel_filename(built[name].name)[1] not in requirement.specifier:
                    raise ValueError(f"Conflicting local source for '{name}'.")
                continue
            result = build_clean_wheel(directory, output, run)
            if result.returncode:
                raise RuntimeError(
                    f"uv build failed ({result.returncode}) for local source '{name}'."
                )
            matches = [
                wheel
                for wheel in output.glob("*.whl")
                if parse_wheel_filename(wheel.name)[0] == name
            ]
            if len(matches) != 1 or parse_wheel_filename(matches[0].name)[1] != Version(version):
                raise ValueError(f"Local source for '{name}' did not produce its declared wheel.")
            built[name] = matches[0]
            pending.append(directory)
    return tuple(built[name] for name in sorted(built))


def prepare_install_sources(
    project: Path,
    distribution: str,
    output: Path,
    *,
    extras: tuple[str, ...] = (),
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> InstallSources:
    """Export the locked dependency graph, retaining Git pins and requested dependency extras."""
    root, root_data = _workspace(project)
    if not (root / "uv.lock").is_file():
        sources = {
            **root_data.get("tool", {}).get("uv", {}).get("sources", {}),
            **_manifest(project).get("tool", {}).get("uv", {}).get("sources", {}),
        }
        if any(isinstance(value, dict) and "git" in value for value in sources.values()):
            raise ValueError("Git sources require a current uv.lock before tool installation.")
        return InstallSources(
            build_local_dependency_wheels(project, output / "wheels", extras=extras, run=run),
            None,
        )
    exported = run(
        [
            "uv",
            "export",
            "--project",
            str(project),
            "--package",
            distribution,
            "--no-dev",
            "--no-default-groups",
            "--no-hashes",
            "--no-header",
            "--no-annotate",
            "--no-emit-project",
            "--locked",
            *(item for extra in extras for item in ("--extra", extra)),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if exported.returncode:
        detail = (
            "project uv.lock is not current"
            if "lockfile needs to be updated" in (exported.stderr or "").lower()
            else "locked dependency export failed; uv stderr withheld to protect credentials"
        )
        raise RuntimeError(f"uv export failed ({exported.returncode}): {detail}.")
    output.mkdir(parents=True, exist_ok=True)
    wheel_dir = output / "wheels"
    wheel_dir.mkdir(exist_ok=True)
    wheels: dict[str, Path] = {}
    requirements: list[str] = []
    for raw in exported.stdout.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-e ") or line.startswith(_LOCAL_SOURCE_PREFIXES):
            location, *marker = _MARKER_SEPARATOR.split(line.removeprefix("-e "), maxsplit=1)
            location = location.strip()
            # Stackemic builds local sources itself, so it applies their markers: the
            # installer applies only the markers of the requirements file.
            if marker and not Marker(marker[0].strip()).evaluate():
                continue
            directory = (root / location).resolve()
            if directory.suffix == ".whl" and directory.is_file():
                # The requirements file is in another folder, so the wheel needs its full address.
                requirements.append(directory.as_uri())
                continue
            if not (directory / "pyproject.toml").is_file():
                raise ValueError(f"Locked local source '{location}' has no pyproject.toml.")
            if directory == project.resolve():
                raise ValueError(f"Locked local source '{location}' is the application itself.")
            built = build_clean_wheel(directory, wheel_dir, run)
            if built.returncode:
                raise RuntimeError(f"uv build failed ({built.returncode}) for locked local source.")
            identity = _manifest(directory).get("project", {}).get("name")
            name = canonicalize_name(identity or "")
            matches = [
                item
                for item in wheel_dir.glob("*.whl")
                if parse_wheel_filename(item.name)[0] == name
            ]
            if len(matches) != 1 or name in wheels:
                raise ValueError("Locked local source did not produce one unique wheel.")
            wheels[name] = matches[0]
            continue
        if line.startswith("-"):
            raise ValueError("Unsupported option in locked dependency export.")
        requirements.append(line)
    path = output / "locked-requirements.txt"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write("\n".join(requirements) + "\n")
    return InstallSources(tuple(wheels[name] for name in sorted(wheels)), path)
