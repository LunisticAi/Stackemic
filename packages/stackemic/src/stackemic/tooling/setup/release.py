"""Release line and global uv tool inspection shared by ``init``, ``setup``, and ``update``."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from packaging.version import InvalidVersion, Version

from stackemic import version as stackemic_version

_VERSION_PATTERN = re.compile(r"\d+(?:\.\d+){1,2}")


class ToolStatus(str, Enum):
    MISSING = "missing"
    COMPATIBLE = "compatible"
    OUTDATED = "outdated"
    CONFLICTING = "conflicting"


@dataclass(frozen=True)
class ToolInspection:
    tool: str
    status: ToolStatus
    executable: Path | None = None
    version: str | None = None
    detail: str = ""


def current_version() -> Version:
    """Return the version of the running Stackemic CLI."""
    return Version(stackemic_version.__version__)


def release_line() -> tuple[Version, Version]:
    """Return the inclusive lower and exclusive upper bound of the running release line."""
    current = current_version()
    return current, Version(f"{current.major}.{current.minor + 1}.0")


def exact_specifier(package: str) -> str:
    """Return a Python requirement that pins ``package`` to the running release."""
    return f"{package}=={current_version()}"


def dependency_specifier(package: str) -> str:
    """Return a Python requirement that pins ``package`` to the running release line."""
    current, upper = release_line()
    return f"{package}>={current.major}.{current.minor},<{upper.major}.{upper.minor}"


def npm_specifier() -> str:
    """Return an npm range that pins a package to the running release line."""
    current, upper = release_line()
    return f">={current.major}.{current.minor}.0 <{upper.major}.{upper.minor}.0"


def parse_version(text: str) -> Version | None:
    """Return the first dotted version in ``text``, or ``None``."""
    match = _VERSION_PATTERN.search(text)
    if not match:
        return None
    try:
        return Version(match.group(0))
    except InvalidVersion:
        return None


__all__ = [
    "ToolInspection",
    "ToolStatus",
    "current_version",
    "dependency_specifier",
    "exact_specifier",
    "npm_specifier",
    "parse_version",
    "release_line",
]
