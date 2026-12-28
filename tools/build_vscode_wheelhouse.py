from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import re
import shutil
import subprocess
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

# The launcher installs `stackemic-lsp`; these are its packages from this workspace.
REQUIRED_PACKAGES = frozenset({"stackemic-core", "stackemic-lsp"})
INSTALLER_PACKAGE = "pip"


def _pip_version() -> str:
    """Return the pip version of this interpreter, which also downloads the wheelhouse."""
    return importlib.metadata.version(INSTALLER_PACKAGE)


def _canonical_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def _wheel_metadata(path: Path) -> tuple[str, str]:
    with zipfile.ZipFile(path) as archive:
        metadata_paths = [
            name for name in archive.namelist() if name.endswith(".dist-info/METADATA")
        ]
        if len(metadata_paths) != 1:
            raise ValueError(f"Wheel '{path}' must contain exactly one METADATA file.")
        metadata = Parser().parsestr(archive.read(metadata_paths[0]).decode("utf-8"))
    name = _canonical_name(str(metadata.get("Name") or ""))
    version = str(metadata.get("Version") or "").strip()
    if not name or not version:
        raise ValueError(f"Wheel '{path}' has incomplete package metadata.")
    return name, version


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _target() -> dict[str, str]:
    system = {"darwin": "darwin", "linux": "linux", "windows": "win32"}.get(
        platform.system().lower()
    )
    machine = platform.machine().lower()
    architecture = {
        "aarch64": "arm64",
        "amd64": "x64",
        "arm64": "arm64",
        "x86_64": "x64",
    }.get(machine)
    if system is None or architecture is None:
        raise ValueError(f"Unsupported VSIX target: {platform.system()} / {platform.machine()}")
    return {
        "architecture": architecture,
        "os": system,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
    }


def build_wheelhouse(
    candidate_dir: Path, wheelhouse: Path, extension_version: str
) -> dict[str, object]:
    candidates: dict[str, Path] = {}
    for path in sorted(candidate_dir.glob("*.whl")):
        name, version = _wheel_metadata(path)
        if name not in REQUIRED_PACKAGES:
            continue
        if name in candidates:
            raise ValueError(f"Candidate wheel directory contains duplicate package '{name}'.")
        if version != extension_version:
            raise ValueError(
                f"Candidate package '{name}' has version {version}; expected {extension_version}."
            )
        candidates[name] = path
    missing = sorted(REQUIRED_PACKAGES - set(candidates))
    if missing:
        raise ValueError(f"Candidate wheel directory is missing: {', '.join(missing)}")

    installer_version = _pip_version()
    installer_requirement = f"{INSTALLER_PACKAGE}=={installer_version}"
    shutil.rmtree(wheelhouse, ignore_errors=True)
    wheelhouse.mkdir(parents=True)
    # The extension creates its server environment without ensurepip and installs
    # the server with this bundled pip wheel, so hosts without ensurepip work.
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "download",
            "--disable-pip-version-check",
            "--dest",
            str(wheelhouse),
            "--only-binary=:all:",
            "--find-links",
            str(candidate_dir),
            *(str(candidates[name]) for name in sorted(candidates)),
            installer_requirement,
        ],
        check=True,
    )

    wheels = []
    packages: dict[str, str] = {}
    for path in sorted(wheelhouse.glob("*.whl")):
        name, version = _wheel_metadata(path)
        if name in packages:
            raise ValueError(f"Resolved wheelhouse contains duplicate package '{name}'.")
        packages[name] = version
        wheels.append(
            {
                "filename": path.name,
                "name": name,
                "sha256": _sha256(path),
                "size": path.stat().st_size,
                "version": version,
            }
        )
    for name in REQUIRED_PACKAGES:
        if packages.get(name) != extension_version:
            raise ValueError(
                f"Resolved wheelhouse does not contain exact {name}=={extension_version}."
            )
    if packages.get(INSTALLER_PACKAGE) != installer_version:
        raise ValueError(f"Resolved wheelhouse does not contain exact {installer_requirement}.")

    manifest = {
        "extension_version": extension_version,
        "format_version": 1,
        "packages": packages,
        "target": _target(),
        "wheels": wheels,
    }
    manifest_path = wheelhouse / "wheelhouse-manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, allow_nan=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a target-qualified VSIX wheelhouse.")
    parser.add_argument("--candidate-dir", type=Path, required=True)
    parser.add_argument("--wheelhouse", type=Path, required=True)
    parser.add_argument("--extension-version", required=True)
    args = parser.parse_args()
    manifest = build_wheelhouse(
        args.candidate_dir.resolve(),
        args.wheelhouse.resolve(),
        args.extension_version,
    )
    print(json.dumps(manifest, allow_nan=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
