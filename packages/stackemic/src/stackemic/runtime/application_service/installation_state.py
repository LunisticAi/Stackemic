"""File states that decide the identity of an installed application.

The runtime identity hashes the content of every participating distribution. A caller that
keeps a result for the same installation compares these states instead: it reads the
``stat`` data of each path and opens no file.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .artifact import (
    _DATABASE_STATE_DIRECTORY_SUFFIXES,
    _NON_RUNTIME_SOURCE_DIRECTORIES,
    _editable_source_root,
    _immutable_distribution_files,
    _is_runtime_distribution_file,
    _participating_distributions,
    _recorded_paths,
    editable_source_folders,
)

MISSING_PATH_STATE = "missing"


def path_state(path: Path | str) -> str:
    """Return the state of one path, or ``MISSING_PATH_STATE``.

    The change time does not take part: installers hard-link one cached file into several
    environments, and each new link changes the change time of the shared file.
    """

    try:
        inspected = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return MISSING_PATH_STATE
    return ":".join(
        str(value)
        for value in (
            inspected.st_dev,
            inspected.st_ino,
            inspected.st_mode,
            inspected.st_size,
            inspected.st_mtime_ns,
        )
    )


def application_installation_states(app_name: str) -> dict[str, str]:
    """Return the state of each path that decides the runtime identity of ``app_name``.

    While every state stays the same, the identity stays the same. The reverse is not true:
    a changed state can give the same identity, for example after a file was only touched.
    """

    paths: set[Path] = set(_environment_paths())
    for distribution in _participating_distributions(app_name):
        paths.update(_distribution_paths(distribution))
    return {str(path): path_state(path) for path in sorted(paths)}


def _environment_paths() -> Iterator[Path]:
    """Yield the interpreter and the folders that decide which distributions are installed."""

    yield Path(os.path.abspath(sys.executable))
    yield Path(sys.prefix) / "pyvenv.cfg"
    for entry in sys.path:
        folder = Path(os.path.abspath(entry or os.curdir))
        yield folder
        if folder.is_dir():
            yield from folder.glob("*.pth")


def _distribution_paths(distribution: Any) -> Iterator[Path]:
    metadata_root = getattr(distribution, "_path", None)
    if metadata_root is not None:
        root = Path(os.path.abspath(metadata_root))
        yield root
        if root.is_dir():
            yield from (path for path in root.iterdir() if path.is_file())
    for relative in _recorded_paths(distribution):
        # A recorded file that is missing now changes the identity when it comes back.
        if _is_runtime_distribution_file(relative):
            yield Path(os.path.abspath(distribution.locate_file(relative)))
    for _relative, path in _immutable_distribution_files(distribution):
        yield path
    source_root = _editable_source_root(distribution)
    if source_root is not None:
        # A new module or migrations folder changes the state of the folder that holds it.
        yield source_root
        yield source_root / "src"
        for folder in editable_source_folders(distribution, source_root):
            yield folder
            yield from _source_folders(folder)


def _source_folders(source_root: Path) -> Iterator[Path]:
    """Yield each folder below an identity root where a new file changes the identity."""

    for folder, names, _files in os.walk(source_root):
        yield Path(folder)
        names[:] = [
            name
            for name in names
            if name.lower() not in _NON_RUNTIME_SOURCE_DIRECTORIES
            and not name.lower().endswith(_DATABASE_STATE_DIRECTORY_SUFFIXES)
        ]


__all__ = ["MISSING_PATH_STATE", "application_installation_states", "path_state"]
