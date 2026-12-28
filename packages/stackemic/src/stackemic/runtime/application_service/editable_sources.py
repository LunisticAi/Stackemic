"""The folders and files of an editable distribution that its runtime loads.

An editable install points to a whole project folder. That folder also holds files that
no runtime loads: other worktrees, test data, tools. The runtime identity reads the import
roots and the Alembic files, and nothing else of the project.

Every ``source_root`` here is the resolved root of the editable install.
"""

from __future__ import annotations

import configparser
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from stackemic.packaging.entry_points import (
    ADAPTER_APPLICATIONS_ENTRY_POINT_GROUP,
    APPLICATIONS_ENTRY_POINT_GROUP,
)

from .file_exports import ADAPTER_APPLICATION_EXPORT_VALUE, APPLICATION_EXPORT_VALUE

_FLAT_LAYOUT_EXPORTS = frozenset(
    {
        (APPLICATIONS_ENTRY_POINT_GROUP, APPLICATION_EXPORT_VALUE),
        (ADAPTER_APPLICATIONS_ENTRY_POINT_GROUP, ADAPTER_APPLICATION_EXPORT_VALUE),
    }
)
_ALEMBIC_INI = "alembic.ini"
_MIGRATIONS_DIRECTORY = "migrations"
# The separators that Alembic accepts for ``version_locations``; without one it splits on
# spaces and commas.
_ALEMBIC_PATH_SEPARATORS = {
    "newline": r"\n",
    "os": re.escape(os.pathsep),
    "space": " ",
    ":": ":",
    ";": ";",
}


def linked_source_error(path: Path) -> RuntimeError:
    return RuntimeError(f"Editable distribution sources must not contain symlinks: '{path}'.")


def library_import_roots(distribution: Any, source_root: Path) -> tuple[Path, ...]:
    """Return the import roots of an editable library.

    The ``.pth`` entries inside the source root name them. Without one, ``src`` (or the
    root itself) is the import root.
    """

    roots = {
        resolved
        for entry in _path_entries(distribution)
        if (resolved := _folder_inside(entry, source_root)) is not None
    }
    return tuple(sorted(roots)) or (_default_import_root(source_root),)


def application_import_roots(
    distribution: Any,
    source_root: Path,
    *,
    recorded_root: Path | None,
    has_package_mappings: bool,
) -> tuple[Path, ...]:
    """Return the import roots of an editable application.

    The project folder is the root of a flat application: the loader reads ``app.py`` there
    without ``sys.path``. Any other application loads the ``.pth`` entries inside its source
    root. A package mapping replaces those entries, so the default root applies only without
    both. An import root that is a link to another folder is refused: the identity would
    miss the code behind it.
    """

    if _has_flat_layout(distribution):
        return (source_root,)
    roots: set[Path] = set()
    for entry in _path_entries(distribution):
        resolved = _folder_inside(entry, source_root)
        if resolved is not None:
            roots.add(resolved)
        elif entry.is_dir() and any(
            root in entry.parents for root in (source_root, recorded_root) if root is not None
        ):
            raise linked_source_error(entry)
    if roots or has_package_mappings:
        return tuple(sorted(roots))
    default = _default_import_root(source_root)
    if default.is_symlink():
        raise linked_source_error(default)
    return (default,)


def migration_paths(source_root: Path) -> tuple[Path, ...]:
    """Return ``alembic.ini``, ``migrations/``, and the folders that ``alembic.ini`` names.

    The runtime reads them from the project folder, also when the code is in ``src``. A path
    can be missing. A folder outside the source root belongs to another distribution.
    """

    ini = source_root / _ALEMBIC_INI
    paths = {ini, source_root / _MIGRATIONS_DIRECTORY}
    for location in _alembic_locations(ini):
        path = Path(os.path.abspath(source_root / location))
        if path == source_root or source_root in path.parents:
            paths.add(path)
    for path in paths:
        for part in (path, *path.parents):
            if part == source_root:
                break
            if part.is_symlink():
                raise linked_source_error(part)
    return tuple(sorted(paths))


def _has_flat_layout(distribution: Any) -> bool:
    return any(
        (str(getattr(entry_point, "group", "")), str(getattr(entry_point, "value", "")))
        in _FLAT_LAYOUT_EXPORTS
        for entry_point in getattr(distribution, "entry_points", ()) or ()
    )


def _path_entries(distribution: Any) -> Iterator[Path]:
    """Yield the folders that the ``.pth`` files of the distribution add to ``sys.path``."""

    for raw_path in getattr(distribution, "files", ()) or ():
        if not str(raw_path).endswith(".pth"):
            continue
        try:
            text = Path(distribution.locate_file(raw_path)).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for line in text.splitlines():
            entry = line.strip()
            if entry and not entry.startswith(("#", "import ", "import\t")):
                yield Path(os.path.abspath(entry))


def _folder_inside(entry: Path, source_root: Path) -> Path | None:
    resolved = Path(os.path.realpath(entry))
    inside = resolved == source_root or source_root in resolved.parents
    return resolved if inside and resolved.is_dir() else None


def _default_import_root(source_root: Path) -> Path:
    source_layout = source_root / "src"
    return source_layout if source_layout.is_dir() else source_root


def _alembic_locations(ini: Path) -> tuple[str, ...]:
    """Return the folders that ``alembic.ini`` names, read without an import of Alembic.

    A ``package:folder`` location is in an installed package, so it is left out. A file that
    cannot be parsed gives no folder: the migration check of the runtime reports it.
    """

    parser = configparser.ConfigParser({"here": str(ini.parent).replace("%", "%%")})
    try:
        parser.read(ini, encoding="utf-8")
        section = dict(parser.items("alembic")) if parser.has_section("alembic") else {}
    except (configparser.Error, OSError, UnicodeDecodeError):
        return ()
    separator = section.get("path_separator") or section.get("version_path_separator") or ""
    versions = re.split(
        _ALEMBIC_PATH_SEPARATORS.get(separator.strip(), r"[,\s]+"),
        section.get("version_locations", ""),
    )
    locations = (item.strip() for item in (section.get("script_location", ""), *versions))
    return tuple(item for item in locations if item and (os.path.isabs(item) or ":" not in item))


__all__ = [
    "application_import_roots",
    "library_import_roots",
    "linked_source_error",
    "migration_paths",
]
