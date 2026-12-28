"""Canonical Python import and model identities for analyzer inputs."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Iterable, Mapping

from .config import AnalyzerConfig


def _resolved(path: Path) -> Path:
    expanded = path.expanduser()
    try:
        return expanded.resolve()
    except OSError:
        return expanded.absolute()


def python_import_roots(config: AnalyzerConfig) -> tuple[Path, ...]:
    """Return explicit roots first, followed by application-declared roots."""
    project_root = _resolved(config.project_root)
    configured_candidates = _configured_import_paths(
        config.metadata_import_paths,
        relative_to=project_root,
    )
    candidates: list[Path] = list(configured_candidates)
    configured = set(configured_candidates)

    src_root = project_root / "src"
    if src_root.is_dir():
        candidates.append(_resolved(src_root))
    pyproject = project_root / "pyproject.toml"
    if pyproject.is_file():
        candidates.extend(_pyproject_import_roots(pyproject))
    candidates.append(project_root)

    return tuple(
        dict.fromkeys(
            candidate
            for candidate in candidates
            if candidate in configured or _is_directory(candidate)
        )
    )


def _configured_import_paths(
    values: tuple[str, ...],
    *,
    relative_to: Path,
) -> tuple[Path, ...]:
    roots: list[Path] = []
    for raw_entry in values:
        entry = str(raw_entry).strip()
        if not entry:
            continue
        path = Path(entry).expanduser()
        roots.append(_resolved(path if path.is_absolute() else relative_to / path))
    return tuple(roots)


def _pyproject_import_roots(pyproject: Path) -> tuple[Path, ...]:
    payload = _read_pyproject(pyproject)
    if payload is None:
        return ()
    root = pyproject.parent
    tool = _mapping(payload.get("tool"))
    candidates: list[Path] = []

    pytest_options = _mapping(_mapping(tool.get("pytest")).get("ini_options"))
    candidates.extend(_relative_paths(pytest_options.get("pythonpath"), root))

    mypy = _mapping(tool.get("mypy"))
    candidates.extend(_relative_paths(mypy.get("mypy_path"), root))

    for name in ("pyright", "basedpyright"):
        candidates.extend(
            _relative_paths(
                _mapping(tool.get(name)).get("extraPaths"),
                root,
            )
        )

    setuptools = _mapping(tool.get("setuptools"))
    package_find = _mapping(_mapping(setuptools.get("packages")).get("find"))
    candidates.extend(_relative_paths(package_find.get("where"), root))
    package_dir = _mapping(setuptools.get("package-dir"))
    candidates.extend(_relative_paths(package_dir.get(""), root))

    poetry = _mapping(tool.get("poetry"))
    packages = poetry.get("packages")
    if isinstance(packages, list):
        for package in packages:
            package_mapping = _mapping(package)
            candidates.extend(_relative_paths(package_mapping.get("from"), root))

    pdm_build = _mapping(_mapping(tool.get("pdm")).get("build"))
    candidates.extend(_relative_paths(pdm_build.get("package-dir"), root))

    hatch_wheel = _mapping(
        _mapping(_mapping(_mapping(tool.get("hatch")).get("build")).get("targets")).get("wheel")
    )
    hatch_packages = hatch_wheel.get("packages")
    if isinstance(hatch_packages, list):
        for package in hatch_packages:
            if not isinstance(package, str) or not package.strip():
                continue
            package_path = _resolved(root / package)
            candidates.append(package_path.parent)

    return tuple(dict.fromkeys(candidate for candidate in candidates if _is_directory(candidate)))


def _read_pyproject(path: Path) -> Mapping[str, Any] | None:
    try:
        with path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    return payload if isinstance(payload, Mapping) else None


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _relative_paths(value: object, root: Path) -> tuple[Path, ...]:
    entries: Iterable[object]
    if isinstance(value, str):
        entries = _split_path_setting(value)
    elif isinstance(value, list):
        entries = value
    else:
        return ()
    paths: list[Path] = []
    for entry in entries:
        if not isinstance(entry, str) or not entry.strip():
            continue
        path = Path(entry.strip()).expanduser()
        paths.append(_resolved(path if path.is_absolute() else root / path))
    return tuple(paths)


def _split_path_setting(value: str) -> tuple[str, ...]:
    normalized = value.replace(",", os.pathsep)
    return tuple(part.strip() for part in normalized.split(os.pathsep) if part.strip())


def _is_directory(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def module_name_for_path(
    path: Path | str,
    import_roots: tuple[Path, ...],
) -> str | None:
    """Resolve a Python file under the first matching import root."""
    source_path = _resolved(Path(path))
    for raw_root in import_roots:
        root = _resolved(raw_root)
        try:
            relative = source_path.relative_to(root)
        except ValueError:
            continue
        if relative.suffix != ".py":
            return None
        parts = list(relative.with_suffix("").parts)
        if parts and parts[-1] == "__init__":
            parts.pop()
        if not parts or any(not part.isidentifier() for part in parts):
            return None
        return ".".join(parts)
    return None


def model_id(module: str | None, class_name: str) -> str | None:
    """Build the only model identity trusted by the analyzer."""
    normalized_module = str(module or "").strip()
    normalized_name = str(class_name or "").strip()
    if not normalized_module or not normalized_name:
        return None
    return f"{normalized_module}:{normalized_name}"


__all__ = [
    "model_id",
    "module_name_for_path",
    "python_import_roots",
]
