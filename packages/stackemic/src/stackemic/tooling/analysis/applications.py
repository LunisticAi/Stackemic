"""Application ownership discovery for repository-aware analysis."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from .config import AnalyzerConfig
from .metadata_types import MetadataDiagnostic


@dataclass(frozen=True)
class ApplicationContext:
    identity: str
    root: Path
    worktree_root: Path
    config: AnalyzerConfig
    manifest_path: Path | None = None
    diagnostics: tuple[MetadataDiagnostic, ...] = ()


@dataclass(frozen=True)
class ApplicationPartition:
    application: ApplicationContext
    paths: tuple[Path, ...]


class ApplicationLocator:
    def __init__(self, base_config: AnalyzerConfig) -> None:
        self.base_config = base_config

    def locate(self, path: Path | str) -> ApplicationContext:
        source_path = Path(path).expanduser().resolve()
        worktree_root = find_worktree_root(
            source_path,
            fallback=self.base_config.project_root,
        )
        manifest_path, manifest = _find_orbit_manifest(source_path, worktree_root)
        if manifest_path is None:
            application_root = find_python_project_root(
                source_path,
                worktree_root=worktree_root,
            )
            return ApplicationContext(
                identity=application_root.as_posix(),
                root=application_root,
                worktree_root=worktree_root,
                config=_root_application_config(
                    self.base_config,
                    application_root,
                ),
            )

        root = manifest_path.parent.resolve()
        config, diagnostics = _plugin_application_config(
            self.base_config,
            root=root,
            manifest_path=manifest_path,
            manifest=manifest,
        )
        return ApplicationContext(
            identity=manifest_path.as_posix(),
            root=root,
            worktree_root=worktree_root,
            config=config,
            manifest_path=manifest_path,
            diagnostics=diagnostics,
        )

    def partition(self, paths: Iterable[Path | str]) -> tuple[ApplicationPartition, ...]:
        grouped: dict[str, tuple[ApplicationContext, list[Path]]] = {}
        for raw_path in paths:
            path = Path(raw_path).expanduser().resolve()
            application = self.locate(path)
            if application.identity not in grouped:
                grouped[application.identity] = (application, [])
            grouped[application.identity][1].append(path)
        return tuple(
            ApplicationPartition(application=application, paths=tuple(partition_paths))
            for application, partition_paths in grouped.values()
        )


def find_worktree_root(path: Path | str, *, fallback: Path) -> Path:
    candidate = Path(path).expanduser().resolve()
    current = candidate if candidate.is_dir() else candidate.parent
    for directory in (current, *current.parents):
        if (directory / ".git").exists():
            return directory.resolve()
    return Path(fallback).expanduser().resolve()


def common_worktree_root(paths: Iterable[Path | str], *, fallback: Path) -> Path:
    roots = {find_worktree_root(Path(path), fallback=fallback) for path in paths}
    if len(roots) == 1:
        return next(iter(roots))
    return Path(fallback).expanduser().resolve()


def find_python_project_root(
    path: Path | str,
    *,
    worktree_root: Path,
) -> Path:
    """Return the nearest declared Python project inside a worktree."""
    source_path = Path(path).expanduser().resolve()
    current = source_path if source_path.is_dir() else source_path.parent
    resolved_worktree = worktree_root.expanduser().resolve()
    for directory in (current, *current.parents):
        if any(
            (directory / marker).is_file() for marker in ("pyproject.toml", "setup.cfg", "setup.py")
        ):
            return directory.resolve()
        if directory == resolved_worktree:
            break
    return resolved_worktree


def _find_orbit_manifest(
    path: Path,
    worktree_root: Path,
) -> tuple[Path | None, Mapping[str, object] | None]:
    current = path if path.is_dir() else path.parent
    for directory in (current, *current.parents):
        manifest_path = directory / "plugin.json"
        if manifest_path.is_file():
            try:
                raw = manifest_path.read_text(encoding="utf-8")
                payload = json.loads(raw)
            except (OSError, json.JSONDecodeError):
                payload = None
                raw = ""
            if isinstance(payload, Mapping) and "stackemic_orbit" in payload:
                return manifest_path.resolve(), payload
            if "stackemic_orbit" in raw:
                return manifest_path.resolve(), None
        if directory == worktree_root:
            break
    return None, None


def _root_application_config(
    base: AnalyzerConfig,
    application_root: Path,
) -> AnalyzerConfig:
    return AnalyzerConfig(
        project_root=application_root,
        application_id=base.application_id,
        metadata_module=base.metadata_module,
        metadata_symbol=base.metadata_symbol,
        metadata_import_paths=base.metadata_import_paths,
        metadata_timeout_ms=base.metadata_timeout_ms,
        metadata_artifacts_path=_resolve_optional_path(
            base.metadata_artifacts_path,
            relative_to=application_root,
        ),
        metadata_python=base.metadata_python,
        trusted=base.trusted,
    )


def _plugin_application_config(
    base: AnalyzerConfig,
    *,
    root: Path,
    manifest_path: Path,
    manifest: Mapping[str, object] | None,
) -> tuple[AnalyzerConfig, tuple[MetadataDiagnostic, ...]]:
    orbit = manifest.get("stackemic_orbit") if manifest is not None else None
    module: str | None = None
    symbol = "orbit"
    import_paths: tuple[Path, ...] | None = None
    artifacts_path: Path | None = None
    application_id: str | None = None
    error: str | None = None

    if isinstance(orbit, Mapping):
        allowed_keys = {
            "application_id",
            "artifacts_path",
            "import_paths",
            "module",
            "symbol",
        }
        unknown_keys = sorted(str(key) for key in orbit if key not in allowed_keys)
        raw_module = orbit.get("module")
        raw_symbol = orbit.get("symbol", "orbit")
        raw_application_id = orbit.get("application_id")
        module = raw_module.strip() if isinstance(raw_module, str) else None
        symbol = raw_symbol.strip() if isinstance(raw_symbol, str) else ""
        application_id = (
            raw_application_id.strip()
            if isinstance(raw_application_id, str) and raw_application_id.strip()
            else None
        )
        import_paths = _manifest_paths(orbit.get("import_paths"), root)
        artifacts_path = _manifest_path(orbit.get("artifacts_path"), root)
        if unknown_keys:
            error = f"stackemic_orbit contains unsupported keys: {', '.join(unknown_keys)}"
        elif not module or not symbol:
            error = "stackemic_orbit requires non-empty 'module' and 'symbol' values"
        elif import_paths == ():
            error = "stackemic_orbit 'import_paths' must be a non-empty list of paths"
    else:
        error = "stackemic_orbit must be a mapping"

    diagnostics: tuple[MetadataDiagnostic, ...] = ()
    if error is not None:
        diagnostics = (
            MetadataDiagnostic(
                code="STACKEMIC_APPLICATION_MANIFEST_INVALID",
                message=f"{manifest_path}: {error}",
            ),
        )
        module = None
        symbol = "orbit"

    if import_paths is None:
        src_root = root / "src"
        import_paths = (src_root if src_root.is_dir() else root,)

    return (
        AnalyzerConfig(
            project_root=root,
            application_id=application_id,
            metadata_module=module,
            metadata_symbol=symbol,
            metadata_import_paths=tuple(path.as_posix() for path in import_paths),
            metadata_timeout_ms=base.metadata_timeout_ms,
            metadata_artifacts_path=artifacts_path,
            metadata_python=base.metadata_python,
            trusted=base.trusted,
        ),
        diagnostics,
    )


def _manifest_path(value: object, root: Path) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value).expanduser()
    return (root / path).resolve() if not path.is_absolute() else path.resolve()


def _manifest_paths(value: object, root: Path) -> tuple[Path, ...] | None:
    if value is None:
        return None
    if not isinstance(value, list) or not value:
        return ()
    paths: list[Path] = []
    for entry in value:
        path = _manifest_path(entry, root)
        if path is None:
            return ()
        paths.append(path)
    return tuple(dict.fromkeys(paths))


def _resolve_optional_path(path: Path | None, *, relative_to: Path) -> Path | None:
    if path is None:
        return None
    expanded = Path(path).expanduser()
    return (relative_to / expanded).resolve() if not expanded.is_absolute() else expanded.resolve()


__all__ = [
    "ApplicationContext",
    "ApplicationLocator",
    "ApplicationPartition",
    "common_worktree_root",
    "find_python_project_root",
    "find_worktree_root",
]
