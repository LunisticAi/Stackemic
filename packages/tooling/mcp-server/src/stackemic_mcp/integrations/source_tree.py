"""The folders of a project that hold its own source."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

_EXCLUDED_DIRECTORIES = {"__pycache__", "build", "dist", "node_modules", "trees"}


def walk_source(root: Path) -> Iterator[tuple[Path, list[str]]]:
    """Each source folder below ``root`` with its file names.

    Hidden folders and virtual environments hold caches, tool data, and installed packages.
    They can hold many times more Python files than the project.
    """

    for current, directories, files in os.walk(root, followlinks=False):
        if "pyvenv.cfg" in files:
            directories.clear()
            continue
        directories[:] = sorted(
            name
            for name in directories
            if not name.startswith(".") and name not in _EXCLUDED_DIRECTORIES
        )
        yield Path(current), files


__all__ = ["walk_source"]
