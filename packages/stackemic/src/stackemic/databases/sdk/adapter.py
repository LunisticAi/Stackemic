"""Runtime contract implemented by Stackemic database adapters."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

from .capabilities import DatabaseCapabilities
from .errors import DatabaseError
from .schema import SchemaAdapter


@dataclass(frozen=True)
class DatabaseContext:
    app_name: str
    mode: str
    project_root: Path


@dataclass(frozen=True)
class DatabaseBuildResult:
    session_factory: Callable[[], Any]
    db_url: str
    engine: Any
    session_local: Any
    backend_name: str
    capabilities: DatabaseCapabilities
    schema: SchemaAdapter
    context: DatabaseContext | None = None


@dataclass(frozen=True)
class DatabaseReadiness:
    ready: bool
    details: str


@runtime_checkable
class DatabaseAdapter(Protocol):
    name: str

    def build(self, ctx: DatabaseContext | None = None) -> DatabaseBuildResult: ...

    def close(self) -> None: ...

    def resolve_capabilities(self) -> DatabaseCapabilities: ...

    def check_readiness(self) -> DatabaseReadiness: ...

    def classify_error(self, error: Exception) -> DatabaseError | None: ...


__all__ = [
    "DatabaseAdapter",
    "DatabaseBuildResult",
    "DatabaseContext",
    "DatabaseReadiness",
]
