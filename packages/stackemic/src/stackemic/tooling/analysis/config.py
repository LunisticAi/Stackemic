"""Configuration shared by static analyzer entry points."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

DEFAULT_METADATA_TIMEOUT_MS = 10_000


@dataclass(frozen=True)
class AnalyzerConfig:
    project_root: Path
    application_id: str | None = None
    metadata_module: str | None = None
    metadata_symbol: str = "app"
    metadata_import_paths: tuple[str, ...] = ()
    metadata_timeout_ms: int = DEFAULT_METADATA_TIMEOUT_MS
    metadata_artifacts_path: Path | None = None
    # Interpreter that imports the application; defaults to the project's `.venv`.
    metadata_python: str | None = None
    trusted: bool = False
