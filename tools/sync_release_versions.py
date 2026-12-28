"""Write the version of ``version.txt`` into the requirements between Stackemic packages.

``docsdoc bump`` updates the version of each package. It cannot update the requirements that one
package has on another, such as ``stackemic-core==0.3.0`` or ``@lunisticai/stackemic`` in a
``package-lock.json``, or the versions in ``uv.lock``. ``make release-sync`` runs this script after
the bump, and ``check_release_versions.py`` fails until every requirement matches. It needs only
Python: ``uv lock`` fails in a linked worktree, because setmyvibe names ``../Stackemic``.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# The native relay has its own version line.
PYTHON_REQUIREMENT = re.compile(
    r'"(?P<name>stackemic(?!-fastmcp-relay)(?:-[a-z-]+)?(?:\[[a-z,-]+\])?)'
    r'(?P<range>==[0-9][^",]*|>=[0-9]+\.[0-9]+,<[0-9]+\.[0-9]+)"'
)
DOCUMENTATION_REQUIREMENT = re.compile(
    r'("distribution": "stackemic(?!-fastmcp-relay)[a-z-]*", "version_specifier": )"[^"]*"'
)
# An editable package inside this repository. ``../setmyvibe`` has its own version.
LOCKED_PACKAGE = re.compile(
    r'(\[\[package\]\]\nname = "stackemic(?!-fastmcp-relay")[a-z-]*"\nversion = )"[^"]*"'
    r'(\nsource = \{ editable = "(?!\.\.))'
)
# The scope also holds packages of other projects, which have their own versions.
NPM_PACKAGE = re.compile(r"@lunisticai/stackemic(?:-[a-z-]+)?")
VSCODE_EXTENSION = "stackemic"
EXACT = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\S*")
NPM_REQUIREMENT = re.compile(
    r'("@lunisticai/stackemic(?:-[a-z-]+)?": )"[0-9]+\.[0-9]+\.[0-9]+[^"\s]*"'
)


def _release_line(version: str) -> str:
    major, minor = version.split(".")[:2]
    return f">={major}.{minor},<{major}.{int(minor) + 1}"


def python_text(text: str, version: str) -> str:
    """``text`` of a pyproject.toml with each Stackemic requirement on ``version``."""

    def replace(match: re.Match[str]) -> str:
        exact = match["range"].startswith("==")
        line = f"=={version}" if exact else _release_line(version)
        return f'"{match["name"]}{line}"'

    return PYTHON_REQUIREMENT.sub(replace, text)


def documentation_text(text: str, version: str) -> str:
    """``text`` of an adapter's documentation.py with each Stackemic requirement on ``version``."""
    return DOCUMENTATION_REQUIREMENT.sub(rf'\g<1>"{_release_line(version)}"', text)


def lock_text(text: str, version: str) -> str:
    """``text`` of uv.lock with each Stackemic package of the repository on ``version``."""
    return LOCKED_PACKAGE.sub(rf'\g<1>"{version}"\g<2>', text)


def _update_npm_package(package: dict[str, Any], version: str) -> None:
    name = str(package.get("name", ""))
    if (name == VSCODE_EXTENSION or NPM_PACKAGE.fullmatch(name)) and "version" in package:
        package["version"] = version
    for group in ("dependencies", "peerDependencies", "optionalDependencies"):
        for required, wanted in package.get(group, {}).items():
            if NPM_PACKAGE.fullmatch(required) and EXACT.fullmatch(wanted):
                package[group][required] = version


def package_text(text: str, version: str) -> str:
    """``text`` of a package.json with each exact Stackemic requirement on ``version``."""
    return NPM_REQUIREMENT.sub(rf'\g<1>"{version}"', text)


def package_lock_text(text: str, version: str) -> str:
    """``text`` of a package-lock.json with each Stackemic package on ``version``."""
    data = json.loads(text)
    _update_npm_package(data, version)
    for package in data.get("packages", {}).values():
        _update_npm_package(package, version)
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    version = (ROOT / "version.txt").read_text(encoding="utf-8").strip()
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--", "packages", "uv.lock"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    writers = {
        "pyproject.toml": python_text,
        "documentation.py": documentation_text,
        "package.json": package_text,
        "package-lock.json": package_lock_text,
        "uv.lock": lock_text,
    }
    for name in listed.split("\0"):
        path = ROOT / name
        writer = writers.get(path.name)
        if writer is None or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        updated = writer(text, version)
        if updated != text:
            path.write_text(updated, encoding="utf-8")
            print(f"updated {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
