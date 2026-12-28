from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, ClassVar

from stackemic.vectors.provider import VectorBackendBuildResult

from .backend import LanceDBVectorBackend


@dataclass(frozen=True)
class LanceDB:
    """LanceDB vector backend for ``Stackemic(..., vectors=LanceDB(...))``."""

    name: ClassVar[str] = "lancedb"

    enabled: bool = True
    required: bool = False
    uri: str | None = None
    api_key: str | None = None
    region: str | None = None
    table_prefix: str = ""
    upsert_chunk_size: int = 1_000
    delete_chunk_size: int = 10_000
    index_options: dict[str, Any] = field(default_factory=dict)

    def _connect_kwargs(self, uri: str) -> dict[str, Any]:
        kwargs: dict[str, Any] = {}
        if not uri.startswith(("db://", "s3://", "gs://", "az://")):
            # A local database is read by every node of a network: an open table handle must see
            # each new version at once.
            kwargs["read_consistency_interval"] = timedelta(0)
        if self.api_key is not None:
            kwargs["api_key"] = self.api_key
        if self.region is not None:
            kwargs["region"] = self.region
        return kwargs

    def build_vector_backend(
        self,
        *,
        files: Any,
    ) -> VectorBackendBuildResult:
        uri = self.uri if self.uri is not None else str(files.framework_dir("data", "lancedb"))
        backend = LanceDBVectorBackend(
            uri=uri,
            table_prefix=self.table_prefix,
            upsert_chunk_size=self.upsert_chunk_size,
            delete_chunk_size=self.delete_chunk_size,
            **self._connect_kwargs(uri),
        )
        metadata = self.vector_backend_config()
        metadata["uri"] = uri
        return VectorBackendBuildResult(backend=backend, metadata=metadata)

    def vector_backend_config(self) -> dict[str, Any]:
        return {
            "table_prefix": self.table_prefix,
            "index_options": dict(self.index_options),
            "upsert_chunk_size": self.upsert_chunk_size,
            "delete_chunk_size": self.delete_chunk_size,
            "required": self.required,
            "search_modes": ["semantic", "fts", "fuzzy", "hybrid"],
        }

    async def check_vector_readiness(self, app: Any) -> bool | tuple[bool, str]:
        if not self.required:
            return True
        backend = getattr(app, "vector_backend", None)
        if backend is None:
            return False, "lancedb_unavailable"
        try:
            backend._ensure_connected()
            health = await backend.health()
        except Exception:
            return False, "lancedb_unavailable"
        if health.get("status") == "connected":
            return True
        return False, "lancedb_unavailable"


__all__ = ["LanceDB"]
