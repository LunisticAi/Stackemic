from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, ClassVar

from stackemic.vectors.provider import VectorBackendBuildResult

from .backend import SQLiteVectorBackend


@dataclass(frozen=True)
class SQLiteVectors:
    """Exact vector search in one SQLite file, for ``Stackemic(..., vectors=SQLiteVectors())``.

    Attributes:
        enabled: Build the backend. ``False`` starts the application without vectors.
        required: Make the application unready when the file does not open.
        path: The vector file. It must not be the application database. The default is
            ``vectors.db`` in the framework data folder.
        cache_bytes: The most memory that searches keep between calls. A search is fast when the
            vectors of its index fit: rows x dimensions x 4 bytes.
        snapshot_retention: How long a replaced or deleted row stays readable for a scan that
            started before the change.
    """

    name: ClassVar[str] = "sqlite-vectors"

    enabled: bool = True
    required: bool = False
    path: str | Path | None = None
    cache_bytes: int = 256 * 1024 * 1024
    snapshot_retention: timedelta = timedelta(hours=1)

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise TypeError(f"enabled must be a boolean; for a file, pass path={self.enabled!r}")
        if isinstance(self.cache_bytes, bool) or not isinstance(self.cache_bytes, int):
            raise TypeError("cache_bytes must be an integer")
        if self.cache_bytes < 0:
            raise ValueError("cache_bytes must not be negative")
        if not isinstance(self.snapshot_retention, timedelta):
            raise TypeError("snapshot_retention must be a timedelta")
        if self.snapshot_retention < timedelta(0):
            raise ValueError("snapshot_retention must not be negative")
        if self.path is not None and (
            not str(self.path).strip()
            or str(self.path) == ":memory:"
            or str(self.path).startswith("file:")
        ):
            raise ValueError("path must name a file; SQLiteVectors has no in-memory store")

    def build_vector_backend(self, *, files: Any) -> VectorBackendBuildResult:
        path = (
            Path(self.path).expanduser().absolute()
            if self.path is not None
            else Path(files.framework_dir("data", "sqlite-vectors")) / "vectors.db"
        )
        backend = SQLiteVectorBackend(
            path,
            cache_bytes=self.cache_bytes,
            snapshot_retention=self.snapshot_retention,
        )
        return VectorBackendBuildResult(
            backend=backend, metadata={**self.vector_backend_config(), "path": str(path)}
        )

    def vector_backend_config(self) -> dict[str, Any]:
        return {
            "cache_bytes": self.cache_bytes,
            "snapshot_retention_seconds": self.snapshot_retention.total_seconds(),
            "required": self.required,
            "search_modes": ["semantic", "fts", "hybrid"],
        }

    async def check_vector_readiness(self, app: Any) -> bool | tuple[bool, str]:
        if not self.required:
            return True
        backend = getattr(app, "vector_backend", None)
        if backend is None or (await backend.health()).get("status") != "connected":
            return False, "sqlite_vectors_unavailable"
        return True


__all__ = ["SQLiteVectors"]
