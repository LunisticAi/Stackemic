"""Vector backend configuration protocol."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, runtime_checkable

from .backend import VectorBackend


@dataclass(frozen=True)
class VectorBackendBuildResult:
    """Runtime state returned by vector backend configuration."""

    backend: VectorBackend
    metadata: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class VectorBackendProvider(Protocol):
    """Configuration object that provides request-scoped ``Vectors`` storage."""

    name: str

    def build_vector_backend(
        self,
        *,
        files: Any,
    ) -> VectorBackendBuildResult | VectorBackend: ...

    def vector_backend_config(self) -> Mapping[str, Any]: ...

    async def check_vector_readiness(self, app: Any) -> bool | tuple[bool, str]: ...


def is_vector_backend_provider(value: Any) -> bool:
    """Return True for runtime vector backends accepted by ``vectors=...``."""

    return callable(getattr(value, "build_vector_backend", None))


__all__ = [
    "VectorBackendProvider",
    "VectorBackendBuildResult",
    "is_vector_backend_provider",
]
