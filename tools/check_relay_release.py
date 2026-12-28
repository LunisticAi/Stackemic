"""Check a release of the native FastMCP relay.

The relay has its own version line and its own tag, `stackemic-fastmcp-relay-v<version>`.
It ships one prebuilt wheel for each supported platform and one sdist, so that nobody
needs a Rust toolchain to install it.

Usage:
    python tools/check_relay_release.py version --tag <tag>
    python tools/check_relay_release.py artifacts --dist <dir> --version <version>
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parents[1]
RELAY_ROOT = ROOT / "packages/adapters/fastmcp/relay"
DISTRIBUTION = "stackemic-fastmcp-relay"
TAG_PREFIX = f"{DISTRIBUTION}-v"
WHEEL_PLATFORMS = {
    "manylinux_2_28_x86_64": re.compile(r"-manylinux_2_28_x86_64\.whl$"),
    "manylinux_2_28_aarch64": re.compile(r"-manylinux_2_28_aarch64\.whl$"),
    "musllinux_1_2_x86_64": re.compile(r"-musllinux_1_2_x86_64\.whl$"),
    "musllinux_1_2_aarch64": re.compile(r"-musllinux_1_2_aarch64\.whl$"),
    "macosx_*_arm64": re.compile(r"-macosx_\d+_\d+_arm64\.whl$"),
    "macosx_*_x86_64": re.compile(r"-macosx_\d+_\d+_x86_64\.whl$"),
    "win_amd64": re.compile(r"-win_amd64\.whl$"),
    "win_arm64": re.compile(r"-win_arm64\.whl$"),
}


def relay_versions(root: Path = RELAY_ROOT) -> dict[str, str]:
    """The relay version that each version file declares."""
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    cargo = tomllib.loads((root / "Cargo.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((root / "Cargo.lock").read_text(encoding="utf-8"))
    locked = [p["version"] for p in lock["package"] if p["name"] == DISTRIBUTION]
    return {
        "pyproject.toml": pyproject["project"]["version"],
        "Cargo.toml": cargo["package"]["version"],
        "Cargo.lock": locked[0] if len(locked) == 1 else "",
    }


def check_version(tag: str, root: Path = RELAY_ROOT) -> list[str]:
    """Errors when the tag does not name the version of every relay version file."""
    if not tag.startswith(TAG_PREFIX):
        return [f"relay release tag must start with {TAG_PREFIX!r}; got {tag!r}"]
    expected = tag.removeprefix(TAG_PREFIX)
    return [
        f"{name} declares relay version {actual!r}, but the tag is {tag!r}"
        for name, actual in relay_versions(root).items()
        if actual != expected
    ]


def check_artifacts(dist: Path, version: str) -> list[str]:
    """Errors unless dist holds one wheel for each platform and one sdist of version."""
    stem = DISTRIBUTION.replace("-", "_")
    errors: list[str] = []
    files = sorted(path for path in dist.iterdir() if path.is_file())
    wheels = [path for path in files if path.suffix == ".whl"]
    sdists = [path for path in files if path.name.endswith(".tar.gz")]
    for path in files:
        if (
            not path.name.startswith(f"{stem}-{version}-")
            and path.name != f"{stem}-{version}.tar.gz"
        ):
            errors.append(f"unexpected relay artifact for version {version}: {path.name}")
    for wheel in wheels:
        if not any(pattern.search(wheel.name) for pattern in WHEEL_PLATFORMS.values()):
            errors.append(f"unexpected relay wheel platform: {wheel.name}")
    for platform, pattern in WHEEL_PLATFORMS.items():
        count = sum(bool(pattern.search(wheel.name)) for wheel in wheels)
        if count != 1:
            errors.append(
                f"expected one relay wheel for {platform}; found {count}"
                if count
                else f"no wheel for {platform}"
            )
    if [path.name for path in sdists] != [f"{stem}-{version}.tar.gz"]:
        errors.append(
            f"expected exactly one sdist {stem}-{version}.tar.gz; found {[p.name for p in sdists]}"
        )
    return errors


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    version = commands.add_parser("version", help="check the tag against the relay version files")
    version.add_argument("--tag", required=True)
    artifacts = commands.add_parser("artifacts", help="check the built relay wheels and sdist")
    artifacts.add_argument("--dist", type=Path, required=True)
    artifacts.add_argument("--version", required=True)
    args = parser.parse_args(argv)
    if args.command == "version":
        errors = check_version(args.tag)
    else:
        errors = check_artifacts(args.dist, args.version)
    for error in errors:
        print(f"Error: {error}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
