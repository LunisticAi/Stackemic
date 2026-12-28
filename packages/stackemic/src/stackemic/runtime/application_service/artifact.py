"""Deterministic content identity for installed application runtimes."""

from __future__ import annotations

import ast
import csv
import hashlib
import json
import os
import stat
import sys
import threading
import time
from importlib import metadata
from pathlib import Path
from typing import Any, Iterable, Iterator, cast
from urllib.parse import urlsplit

from packaging.markers import UndefinedComparison, UndefinedEnvironmentName
from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name

from stackemic.packaging.entry_points import (
    ADAPTER_APPLICATIONS_ENTRY_POINT_GROUP,
    ADAPTERS_ENTRY_POINT_GROUP,
    APPLICATIONS_ENTRY_POINT_GROUP,
    DEFAULT_ADAPTERS_ENTRY_POINT_GROUP,
    PLUGINS_ENTRY_POINT_GROUP,
)
from stackemic.paths.file_url import path_from_file_url

from .app_registry import InstalledAppNotFound, find_app_entry_point
from .editable_sources import (
    application_import_roots,
    library_import_roots,
    linked_source_error,
    migration_paths,
)

_APPLICATION_ENTRY_POINT_GROUPS = frozenset(
    {
        ADAPTER_APPLICATIONS_ENTRY_POINT_GROUP,
        APPLICATIONS_ENTRY_POINT_GROUP,
    }
)
_EXTENSION_ENTRY_POINT_GROUPS = frozenset(
    {
        ADAPTERS_ENTRY_POINT_GROUP,
        DEFAULT_ADAPTERS_ENTRY_POINT_GROUP,
        PLUGINS_ENTRY_POINT_GROUP,
    }
)
_ARTIFACT_ENTRY_POINT_GROUPS = _APPLICATION_ENTRY_POINT_GROUPS | _EXTENSION_ENTRY_POINT_GROUPS
_CORE_DISTRIBUTION_NAME = "stackemic-core"
_MUTABLE_DISTRIBUTION_FILES = frozenset({"direct_url.json", "record"})
_NON_RUNTIME_SOURCE_FILENAMES = frozenset(
    {
        "agents.md",
        "changelog.md",
        "claude.md",
        "contributing.md",
        # Default outputs of `stackemic endpoints`, `openapi emit`, `router build` and `freeze`.
        "endpoints.md",
        "openapi.json",
        "router.cache.json",
        "stackemic.freeze.json",
        "pdm.lock",
        "poetry.lock",
        "pyproject.toml",
        "readme.md",
        # Generated client outputs (stackemic-client sync and Python client
        # generation) are derived from the runtime and are never runtime input.
        "stackemic.artifacts.json",
        "stackemic.d.ts",
        "stackemic.models.json",
        "stackemic.openapi.json",
        "stackemic.router.json",
        "uv.lock",
    }
)
# Beside code at the project root, only these files are part of the application. A folder there
# counts completely, because prompts and templates have any suffix.
_PROJECT_ROOT_FILE_SUFFIXES = (
    *(".py", ".pyd", ".pyi", ".so"),
    *(".cfg", ".env", ".ini", ".json", ".toml", ".yaml", ".yml"),
)
_NON_RUNTIME_SOURCE_DIRECTORIES = frozenset(
    {
        ".docsdoc",
        ".git",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".stackemic-cache",
        ".venv",
        "__pycache__",
        "build",
        "dist",
        "docs",
        "generated-docs",
        "node_modules",
        "tests",
    }
)
# Folders of mutable state that Stackemic keeps beside a database file:
# ``<database>.network``, ``<database>.blobs``, and ``<database>.backups``.
_DATABASE_STATE_DIRECTORY_SUFFIXES = (".network", ".blobs", ".backups")
_FILE_DIGEST_CACHE: dict[Path, tuple[tuple[int, ...] | None, str]] = {}
_FILE_DIGEST_CACHE_LOCK = threading.Lock()
_CLOCK_STEP_NANOSECONDS = 1_000_000_000


def _sha256_payload(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _distribution_name(distribution: Any) -> str:
    try:
        name = distribution.metadata["Name"]
    except (KeyError, TypeError):
        name = ""
    value = str(name or "").strip()
    if not value:
        raise RuntimeError("Installed distribution has no canonical name.")
    return cast(str, canonicalize_name(value))


def _entry_point_records(distribution: Any) -> list[dict[str, str]]:
    records = []
    for entry_point in getattr(distribution, "entry_points", ()) or ():
        group = str(getattr(entry_point, "group", "") or "")
        if group not in _ARTIFACT_ENTRY_POINT_GROUPS:
            continue
        records.append(
            {
                "group": group,
                "name": str(getattr(entry_point, "name", "") or ""),
                "value": str(getattr(entry_point, "value", "") or ""),
            }
        )
    records.sort(key=lambda item: (item["group"], item["name"], item["value"]))
    return records


def _file_state(path: Path) -> tuple[int, ...] | None:
    try:
        inspected = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise RuntimeError("Installed distribution file is unavailable.") from exc
    if stat.S_ISLNK(inspected.st_mode) or not stat.S_ISREG(inspected.st_mode):
        raise RuntimeError("Installed distribution files must be regular non-symlink files.")
    return (
        inspected.st_dev,
        inspected.st_ino,
        inspected.st_mode,
        inspected.st_size,
        inspected.st_mtime_ns,
        inspected.st_ctime_ns,
    )


def _digest_file_contents(path: Path) -> str:
    if not path.exists():
        return hashlib.sha256(b"stackemic:installed-file-missing").hexdigest()
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        return hashlib.sha256(b"stackemic:installed-file-missing").hexdigest()
    except OSError as exc:
        raise RuntimeError("Installed distribution file is unavailable.") from exc
    digest = hashlib.sha256()
    try:
        inspected = os.fstat(descriptor)
        if not stat.S_ISREG(inspected.st_mode):
            raise RuntimeError("Installed distribution files must be regular non-symlink files.")
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
    finally:
        os.close(descriptor)
    return digest.hexdigest()


def _can_change_unseen(state: tuple[int, ...] | None) -> bool:
    """Whether a later write can leave ``state`` as it is.

    A file system clock advances in steps of some milliseconds, so a second write directly after
    the first one can keep both times.
    """

    if state is None:
        return False
    age = time.time_ns() - max(state[-2:])
    return 0 <= age < _CLOCK_STEP_NANOSECONDS


def _installed_file_digest(path: Path) -> str:
    absolute = Path(os.path.abspath(path))
    for _attempt in range(2):
        before = _file_state(absolute)
        with _FILE_DIGEST_CACHE_LOCK:
            cached = _FILE_DIGEST_CACHE.get(absolute)
        if cached is not None and cached[0] == before:
            return cached[1]
        digest = _digest_file_contents(absolute)
        after = _file_state(absolute)
        if before == after:
            if not _can_change_unseen(after):
                with _FILE_DIGEST_CACHE_LOCK:
                    _FILE_DIGEST_CACHE[absolute] = (after, digest)
            return digest
    raise RuntimeError("Installed distribution file changed while its identity was computed.")


def editable_recorded_root(distribution: Any) -> Path | None:
    """Return the editable source root exactly as ``direct_url.json`` records it."""

    read_text = getattr(distribution, "read_text", None)
    if not callable(read_text):
        return None
    try:
        raw = read_text("direct_url.json")
        payload = json.loads(raw) if raw else None
    except (OSError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    directory = payload.get("dir_info")
    parsed = urlsplit(str(payload.get("url") or ""))
    if (
        not isinstance(directory, dict)
        or directory.get("editable") is not True
        or parsed.scheme != "file"
        or parsed.netloc not in {"", "localhost"}
    ):
        return None
    return Path(os.path.abspath(path_from_file_url(str(payload["url"]))))


def _editable_source_root(distribution: Any) -> Path | None:
    """Return the resolved editable source root.

    Symlinks in the recorded root and in its parent folders are resolved, so
    the same source gives the same identity through any path: the real folder,
    a symlinked parent, or a link to the checkout such as a sibling link in a worktree folder.
    The resolved root must be a directory.
    """

    source_root = editable_recorded_root(distribution)
    if source_root is None:
        return None
    resolved = Path(os.path.realpath(source_root))
    try:
        inspected = os.stat(resolved)
    except OSError as exc:
        raise RuntimeError(
            f"Editable distribution source root must be a directory: '{source_root}' "
            f"(resolved: '{resolved}') does not exist."
        ) from exc
    if not stat.S_ISDIR(inspected.st_mode):
        raise RuntimeError(
            f"Editable distribution source root must be a directory: '{source_root}' "
            f"(resolved: '{resolved}') is not a directory."
        )
    return resolved


def _extension_entry_point_modules(distribution: Any) -> tuple[str, ...]:
    """Return source modules declared by active extension entry points.

    Application and adapter-application entry points resolve through the shared
    file-export resolver, so their values never name application source modules.
    """
    modules = {
        str(getattr(entry_point, "value", "") or "").partition(":")[0]
        for entry_point in getattr(distribution, "entry_points", ()) or ()
        if str(getattr(entry_point, "group", "") or "") in _EXTENSION_ENTRY_POINT_GROUPS
        and str(getattr(entry_point, "value", "") or "").partition(":")[0]
    }
    read_text = getattr(distribution, "read_text", None)
    try:
        top_level = read_text("top_level.txt") if callable(read_text) else None
    except OSError:
        top_level = None
    if top_level:
        modules.update(
            line.strip()
            for line in top_level.splitlines()
            if line.strip() and all(part.isidentifier() for part in line.strip().split("."))
        )
    return tuple(sorted(modules))


def _editable_package_mappings(
    distribution: Any,
    source_root: Path,
) -> dict[str, Path]:
    """Read literal package mappings from a setuptools editable finder.

    ``source_root`` is the resolved root from ``_editable_source_root``. The
    finder can record a mapped root through the recorded root (for example a
    link to the checkout) or through the resolved root; both map onto the
    resolved root. Each mapped root must sit under the source root with no
    symlink below it: a link inside the source root can point outside it, and
    the identity would then miss files that the code imports.
    """

    recorded_root = editable_recorded_root(distribution)
    mappings: dict[str, Path] = {}
    for raw_path in getattr(distribution, "files", ()) or ():
        relative = str(raw_path).replace("\\", "/")
        filename = Path(relative).name
        if not filename.startswith("__editable___") or not filename.endswith("_finder.py"):
            continue
        path = Path(distribution.locate_file(raw_path))
        try:
            inspected = os.lstat(path)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise RuntimeError("Editable package mapping is unavailable.") from exc
        if stat.S_ISLNK(inspected.st_mode) or not stat.S_ISREG(inspected.st_mode):
            raise RuntimeError("Editable package mapping must be a regular non-symlink file.")
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError) as exc:
            raise RuntimeError("Editable package mapping is unavailable.") from exc
        for node in tree.body:
            targets: tuple[ast.expr, ...]
            value: ast.expr | None
            if isinstance(node, ast.Assign):
                targets = tuple(node.targets)
                value = node.value
            elif isinstance(node, ast.AnnAssign):
                targets = (node.target,)
                value = node.value
            else:
                continue
            if not any(
                isinstance(target, ast.Name) and target.id == "MAPPING" for target in targets
            ):
                continue
            try:
                if value is None:
                    raise ValueError("Editable package mapping has no value.")
                literal = ast.literal_eval(value)
            except (ValueError, TypeError) as exc:
                raise RuntimeError("Editable package mapping is unavailable.") from exc
            if not isinstance(literal, dict) or not all(
                isinstance(package, str) and isinstance(root, str)
                for package, root in literal.items()
            ):
                raise RuntimeError("Editable package mapping is unavailable.")
            for package, raw_root in literal.items():
                if not package or not all(part.isidentifier() for part in package.split(".")):
                    raise RuntimeError("Editable package mapping is unavailable.")
                mapped_root = Path(raw_root)
                if not mapped_root.is_absolute():
                    mapped_root = source_root / mapped_root
                mapped_root = Path(os.path.abspath(mapped_root))
                if recorded_root is not None and recorded_root != source_root:
                    try:
                        mapped_root = source_root.joinpath(
                            *mapped_root.relative_to(recorded_root).parts
                        )
                    except ValueError:
                        pass
                try:
                    relative_parts = mapped_root.relative_to(source_root).parts
                except ValueError as exc:
                    raise RuntimeError(
                        f"Editable package mapping escapes its source root: '{raw_root}' "
                        f"is outside '{editable_recorded_root(distribution)}' "
                        f"(resolved: '{source_root}')."
                    ) from exc
                current = source_root
                try:
                    for part in relative_parts:
                        current /= part
                        if stat.S_ISLNK(os.lstat(current).st_mode):
                            raise RuntimeError(
                                "Editable package mapping source must not contain a symlink "
                                f"inside the source root: '{current}'."
                            )
                    mapped_stat = os.lstat(mapped_root)
                except RuntimeError:
                    raise
                except OSError as exc:
                    raise RuntimeError("Editable package mapping source is unavailable.") from exc
                if not stat.S_ISDIR(mapped_stat.st_mode):
                    raise RuntimeError(
                        f"Editable package mapping source must be a directory: '{mapped_root}'."
                    )
                previous = mappings.get(package)
                if previous is not None and previous != mapped_root:
                    raise RuntimeError("Editable package mapping contains conflicting roots.")
                mappings[package] = mapped_root
    return mappings


def _distribution_owns_namespace(distribution: Any, namespace: str) -> bool:
    if namespace in _extension_entry_point_modules(distribution):
        return True
    return any(
        Path(distribution.locate_file(relative)).exists()
        for relative in _recorded_paths(distribution)
        if relative.partition("/")[0] == namespace
    )


def _recorded_paths(distribution: Any) -> Iterator[str]:
    """Yield the paths that a distribution records, without a check of each file.

    ``Distribution.files`` checks that every recorded file exists, so its cost grows with
    the size of the distribution. The RECORD text gives the same paths at the cost of one
    read. A distribution without RECORD (egg-info) gives its standard file list.
    """

    read_text = getattr(distribution, "read_text", None)
    try:
        record = read_text("RECORD") if callable(read_text) else None
    except OSError:
        record = None
    if record:
        for row in csv.reader(record.splitlines()):
            if row:
                yield str(metadata.PackagePath(row[0])).replace("\\", "/")
        return
    for raw_path in getattr(distribution, "files", ()) or ():
        yield str(raw_path).replace("\\", "/")


def _is_runtime_distribution_file(relative: str) -> bool:
    path = Path(relative)
    lowered_parts = tuple(part.lower() for part in path.parts)
    return not (
        not relative
        or path.name.lower() in _NON_RUNTIME_SOURCE_FILENAMES
        or any(part in _NON_RUNTIME_SOURCE_DIRECTORIES for part in lowered_parts[:-1])
        or any(part.endswith(_DATABASE_STATE_DIRECTORY_SUFFIXES) for part in lowered_parts[:-1])
        or path.name.lower().endswith(
            (".db", ".lock", ".log", ".pyc", ".pyo", ".sqlite", ".sqlite3")
        )
    )


def _is_project_root_file(name: str) -> bool:
    lowered = name.lower()
    return lowered.endswith(_PROJECT_ROOT_FILE_SUFFIXES) or lowered.startswith(".env.")


def _source_files(
    root: Path,
    modules: tuple[str, ...],
    *,
    distribution_name: str,
    package_mappings: dict[str, Path] | None = None,
) -> list[tuple[str, Path]]:
    records: dict[Path, str] = {}
    bases = (root, root / "src")
    if package_mappings:
        for package_name, mapped_root in sorted(package_mappings.items()):
            if mapped_root.is_symlink() or not mapped_root.is_dir():
                raise RuntimeError(
                    f"Editable distribution sources must be non-symlink directories: '{mapped_root}'."
                )
            for path in sorted(mapped_root.rglob("*")):
                if path.is_symlink():
                    raise linked_source_error(path)
                if not path.is_file():
                    continue
                relative = path.relative_to(mapped_root).as_posix()
                if not _is_runtime_distribution_file(relative):
                    continue
                records[path] = f"editable/{package_name}/{relative}"

        mapping_names = tuple(package_mappings)
        for module_name in modules:
            if any(
                module_name == package or module_name.startswith(f"{package}.")
                for package in mapping_names
            ):
                continue
            if any(package.startswith(f"{module_name}.") for package in mapping_names):
                continue
            top_level = module_name.partition(".")[0]
            raise RuntimeError(
                f"Editable distribution '{distribution_name}' top-level module "
                f"'{top_level}' is missing from '{root}'."
            )
        return sorted(((label, path) for path, label in records.items()), key=lambda item: item[0])

    for module_name in modules:
        top_level = module_name.partition(".")[0]
        found = False
        for base in bases:
            package = base / top_level
            if package.is_symlink():
                raise linked_source_error(package)
            if package.is_dir() and not package.is_symlink():
                for path in sorted(package.rglob("*")):
                    if path.is_symlink():
                        raise linked_source_error(path)
                    if not path.is_file():
                        continue
                    relative = path.relative_to(base).as_posix()
                    if not _is_runtime_distribution_file(relative):
                        continue
                    records[path] = f"editable/{relative}"
                found = True
                break
            module = base / f"{top_level}.py"
            if module.is_symlink():
                raise linked_source_error(module)
            if module.is_file() and not module.is_symlink():
                for path in sorted(base.glob("*.py")):
                    if path.is_symlink():
                        raise linked_source_error(path)
                    if path.is_file():
                        records[path] = f"editable/{path.relative_to(base).as_posix()}"
                found = True
                break
        if not found:
            raise RuntimeError(
                f"Editable distribution '{distribution_name}' top-level module "
                f"'{top_level}' is missing from '{root}'."
            )
    return sorted(((label, path) for path, label in records.items()), key=lambda item: item[0])


def _declares_application_exports(distribution: Any) -> bool:
    return any(
        str(getattr(entry_point, "group", "") or "") in _APPLICATION_ENTRY_POINT_GROUPS
        for entry_point in getattr(distribution, "entry_points", ()) or ()
    )


def _application_source_files(
    root: Path,
    *,
    label_root: Path | None = None,
    excluded_roots: tuple[Path, ...] = (),
) -> list[tuple[str, Path]]:
    """List the runtime files below ``root``, labelled by their path from ``label_root``."""

    resolved_exclusions = tuple(Path(os.path.realpath(root)) for root in excluded_roots)
    records: dict[Path, str] = {}
    root_is_project = root == label_root
    for path in sorted(root.rglob("*")):
        if not _is_runtime_distribution_file(path.relative_to(root).as_posix()):
            continue
        if root_is_project and path.parent == root and not path.is_dir():
            if not _is_project_root_file(path.name):
                continue
        resolved_path = Path(os.path.realpath(path))
        if any(
            resolved_path == excluded or excluded in resolved_path.parents
            for excluded in resolved_exclusions
        ):
            continue
        if path.is_symlink():
            # A linked environment or build folder holds no application source.
            if path.name.lower() in _NON_RUNTIME_SOURCE_DIRECTORIES:
                continue
            raise linked_source_error(path)
        if not path.is_file():
            continue
        records[path] = f"editable/{path.relative_to(label_root or root).as_posix()}"
    return sorted(((label, path) for path, label in records.items()), key=lambda item: item[0])


def _editable_application_paths(
    distribution: Any,
    source_root: Path,
    package_mappings: dict[str, Path],
) -> tuple[Path, ...]:
    """Return the import roots and the migration paths of an editable application."""

    import_roots = application_import_roots(
        distribution,
        source_root,
        recorded_root=editable_recorded_root(distribution),
        has_package_mappings=bool(package_mappings),
    )
    return tuple(sorted({*import_roots, *migration_paths(source_root)}))


def editable_source_folders(distribution: Any, source_root: Path) -> tuple[Path, ...]:
    """Return each folder that the identity reads with its subfolders.

    A folder can be missing: when it appears, the identity changes.
    """

    package_mappings = _editable_package_mappings(distribution, source_root)
    modules = _extension_entry_point_modules(distribution)
    folders = set(package_mappings.values())
    if _declares_application_exports(distribution):
        folders.update(_editable_application_paths(distribution, source_root, package_mappings))
    elif not package_mappings and not modules:
        folders.update(library_import_roots(distribution, source_root))
    if not package_mappings:
        folders.update(
            base / module.partition(".")[0]
            for module in modules
            for base in (source_root, source_root / "src")
        )
    return tuple(sorted(folders))


def _immutable_distribution_files(distribution: Any) -> list[tuple[str, Path]]:
    records: list[tuple[str, Path]] = []
    manifest = tuple(getattr(distribution, "files", ()) or ())
    for raw_path in manifest:
        relative = str(raw_path).replace(os.sep, "/")
        if (
            not _is_runtime_distribution_file(relative)
            or Path(relative).name.lower() in _MUTABLE_DISTRIBUTION_FILES
        ):
            continue
        path = Path(distribution.locate_file(raw_path))
        try:
            inspected = os.lstat(path)
        except FileNotFoundError:
            records.append((relative, path))
            continue
        except OSError as exc:
            raise RuntimeError(f"Installed distribution file '{relative}' is unavailable.") from exc
        if stat.S_ISLNK(inspected.st_mode) or not stat.S_ISREG(inspected.st_mode):
            raise RuntimeError(
                f"Installed distribution file '{relative}' must be a regular non-symlink file."
            )
        records.append((relative, path))
    modules = _extension_entry_point_modules(distribution)
    source_root = _editable_source_root(distribution)
    if source_root is not None:
        package_mappings = _editable_package_mappings(distribution, source_root)
        if _declares_application_exports(distribution):
            for path in _editable_application_paths(distribution, source_root, package_mappings):
                if path.is_file():
                    records.append((f"editable/{path.relative_to(source_root).as_posix()}", path))
                    continue
                records.extend(
                    _application_source_files(
                        path,
                        label_root=source_root,
                        excluded_roots=tuple(package_mappings.values()),
                    )
                )
        elif not package_mappings and not modules:
            # An editable library without entry points or package mappings:
            # its import roots are the code the runtime loads.
            for import_root in library_import_roots(distribution, source_root):
                records.extend(_application_source_files(import_root))
        if package_mappings:
            records.extend(
                _source_files(
                    source_root,
                    modules,
                    distribution_name=_distribution_name(distribution),
                    package_mappings=package_mappings,
                )
            )
        else:
            records.extend(
                _source_files(
                    source_root,
                    modules,
                    distribution_name=_distribution_name(distribution),
                )
            )
    elif not manifest:
        raise RuntimeError(
            f"Installed distribution '{_distribution_name(distribution)}' "
            "does not expose a file manifest."
        )
    records = list({(relative, Path(os.path.abspath(path))) for relative, path in records})
    # Two import roots can give one label, so the path also decides the order.
    records.sort()
    return records


def _distribution_origin(distribution: Any) -> tuple[str, str | int]:
    metadata_root = getattr(distribution, "_path", None)
    if metadata_root is not None:
        return ("path", os.path.abspath(metadata_root))
    return ("object", id(distribution))


def _distribution_descriptor(distribution: Any) -> tuple[Any, ...]:
    return (
        _distribution_origin(distribution),
        str(getattr(distribution, "version", "") or ""),
        tuple(
            sorted(
                str(path).replace(os.sep, "/") for path in getattr(distribution, "files", ()) or ()
            )
        ),
        tuple(
            (record["group"], record["name"], record["value"])
            for record in _entry_point_records(distribution)
        ),
    )


def _core_distribution(
    distributions: Iterable[Any],
    *,
    package_root: Path | None = None,
) -> Any | None:
    loaded_package = Path(os.path.realpath(package_root or Path(__file__).parents[2]))
    candidates: list[tuple[int, str, Any]] = []
    for distribution in distributions:
        if _distribution_name(distribution) != _CORE_DISTRIBUTION_NAME:
            continue
        metadata_root = Path(os.path.realpath(getattr(distribution, "_path", "")))
        editable_root = _editable_source_root(distribution)
        editable_matches = editable_root is not None and loaded_package in {
            editable_root / "stackemic",
            editable_root / "src" / "stackemic",
        }
        metadata_matches = loaded_package in {
            metadata_root.parent / "stackemic",
            metadata_root.parent / "src" / "stackemic",
        }
        if editable_matches or metadata_matches:
            candidates.append(
                (
                    0 if editable_matches else 1,
                    metadata_root.as_posix(),
                    distribution,
                )
            )
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates[0][2]


def _distribution_record(distribution: Any) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    files = _immutable_distribution_files(distribution)
    file_hashes = [(relative, _installed_file_digest(path)) for relative, path in files]
    entry_points = _entry_point_records(distribution)
    record = {
        "content_digest": _sha256_payload(file_hashes),
        "entry_points": entry_points,
        "name": _distribution_name(distribution),
        "version": str(getattr(distribution, "version", "") or ""),
    }
    migration_files = [
        item
        for item in file_hashes
        if "/migrations/" in f"/{item[0].lower()}" or "/.stackemic/" in f"/{item[0].lower()}"
    ]
    return record, migration_files


def artifact_identity(distributions: Iterable[Any]) -> dict[str, Any]:
    """Hash immutable bytes and runtime entry points from participating distributions."""

    records: list[dict[str, Any]] = []
    migration_files: list[tuple[str, str, str]] = []
    seen: dict[str, Any] = {}
    for distribution in distributions:
        name = _distribution_name(distribution)
        first = seen.get(name)
        if first is not None:
            if first is not distribution and _distribution_descriptor(
                first
            ) != _distribution_descriptor(distribution):
                raise RuntimeError(f"Installed distribution canonical name collision for '{name}'.")
            continue
        seen[name] = distribution
        record, distribution_migrations = _distribution_record(distribution)
        records.append(record)
        migration_files.extend((name, path, digest) for path, digest in distribution_migrations)
    records.sort(key=lambda item: item["name"])
    migration_files.sort()
    content = {
        "distributions": records,
        "format_version": 1,
        "migration_manifest_identity": _sha256_payload(migration_files),
    }
    return {**content, "digest": _sha256_payload(content)}


def _participating_distributions(app_name: str) -> tuple[Any, ...]:
    """Select the installed distributions whose content the runtime identity covers.

    The selection reads entry points, RECORD text and requirement metadata. It lists
    the files of a distribution only after it selects it, and parses the metadata of
    each installed distribution once, so its cost follows the participants and not
    the size of the environment.

    Each canonical name resolves to its first installed distribution, the one that
    `importlib.metadata`, entry points and imports use. A later distribution with the
    same name, for example a stale egg-info in a source folder on `sys.path`, is
    shadowed and does not take part. Only the core distribution is chosen by the
    package that is loaded.
    """

    selected: dict[str, Any] = {}
    distributions = tuple(metadata.distributions())

    def select(distribution: Any, name: str) -> None:
        current = selected.get(name)
        if (
            current is not None
            and current is not distribution
            and _distribution_descriptor(current) != _distribution_descriptor(distribution)
        ):
            raise RuntimeError(f"Installed distribution canonical name collision for '{name}'.")
        selected[name] = distribution

    try:
        app_distribution = getattr(find_app_entry_point(app_name), "dist", None)
    except InstalledAppNotFound:
        app_distribution = None
    if app_distribution is not None:
        select(app_distribution, _distribution_name(app_distribution))
    named = tuple(
        (_distribution_name(distribution), distribution) for distribution in distributions
    )
    installed: dict[str, Any] = {}
    for name, distribution in named:
        installed.setdefault(name, distribution)
    core_distribution = _core_distribution(
        distribution for name, distribution in named if name == _CORE_DISTRIBUTION_NAME
    )
    if core_distribution is not None:
        installed[_CORE_DISTRIBUTION_NAME] = core_distribution
        select(core_distribution, _CORE_DISTRIBUTION_NAME)
    for name, distribution in installed.items():
        runtime_extensions = [
            item
            for item in _entry_point_records(distribution)
            if item["group"] != APPLICATIONS_ENTRY_POINT_GROUP
        ]
        if runtime_extensions or _distribution_owns_namespace(distribution, "stackemic"):
            select(distribution, name)
    if app_distribution is not None:
        # Editable libraries the application requires run in the runtime too,
        # for example sibling packages of a uv workspace.
        for name, requirement in _required_distributions(app_distribution, installed):
            if name not in selected and _editable_source_root(requirement) is not None:
                select(requirement, name)
    return tuple(selected[name] for name in sorted(selected))


def _required_distributions(root: Any, by_name: dict[str, Any]) -> list[tuple[str, Any]]:
    """Return the installed distributions that ``root`` requires, directly or transitively.

    ``by_name`` maps each canonical name to its installed distribution. The result
    holds (canonical name, distribution) pairs. Requirement markers are evaluated
    for the running interpreter and for the extras each requirer selected.
    Requirements that are not installed are skipped.
    """

    walked: dict[str, set[str]] = {_distribution_name(root): set()}
    required: list[tuple[str, Any]] = []
    pending: list[tuple[Any, frozenset[str]]] = [(root, frozenset())]
    while pending:
        distribution, extras = pending.pop()
        for raw in getattr(distribution, "requires", None) or ():
            try:
                requirement = Requirement(str(raw))
            except InvalidRequirement:
                continue
            if not _requirement_applies(requirement, extras):
                continue
            name = cast(str, canonicalize_name(requirement.name))
            dependency = by_name.get(name)
            if dependency is None:
                continue
            requested = set(requirement.extras)
            known = walked.get(name)
            if known is not None and requested <= known:
                continue
            if known is None:
                required.append((name, dependency))
                walked[name] = requested
            else:
                known.update(requested)
            pending.append((dependency, frozenset(walked[name])))
    return required


def _requirement_applies(requirement: Requirement, extras: frozenset[str]) -> bool:
    marker = requirement.marker
    if marker is None:
        return True
    try:
        return any(marker.evaluate({"extra": extra}) for extra in (extras or {""}))
    except (UndefinedComparison, UndefinedEnvironmentName):
        return False


def application_artifact_identity(app_name: str) -> dict[str, Any]:
    return artifact_identity(_participating_distributions(app_name))


def execution_identity() -> dict[str, str]:
    """Describe the installation that runs this process.

    The interpreter and the environment prefix are plain paths: they tell two
    installations of one app apart, and a client names them in its errors. A Windows
    service runs with the windowless ``pythonw.exe`` of the installation, so the identity
    names the ``python.exe`` next to it, which runs the commands.
    """

    prefix = str(Path(sys.prefix).expanduser().resolve())
    executable = Path(sys.executable).expanduser().resolve()
    if executable.name.lower() == "pythonw.exe":
        console = executable.with_name("python.exe")
        executable = console if console.is_file() else executable
    return {
        "implementation": sys.implementation.name,
        "interpreter": str(executable),
        "prefix": prefix,
        "python_version": ".".join(str(value) for value in sys.version_info[:3]),
    }


__all__ = ["application_artifact_identity", "artifact_identity", "execution_identity"]
