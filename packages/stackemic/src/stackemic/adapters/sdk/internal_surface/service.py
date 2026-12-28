"""Framework-neutral internal-surface service contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class InternalSurfaceResponse:
    payload: dict[str, Any]
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)


class InternalSurfaceService(Protocol):
    def guard(
        self,
        route: str,
        request: Any,
        *,
        requires_health: bool = False,
    ) -> InternalSurfaceResponse | None: ...

    def health(self, request: Any) -> InternalSurfaceResponse: ...

    async def readiness(self, request: Any) -> InternalSurfaceResponse: ...

    def artifacts(self, request: Any) -> InternalSurfaceResponse: ...

    def devtools_view(self, request: Any) -> InternalSurfaceResponse: ...

    def openapi(self, request: Any) -> InternalSurfaceResponse: ...

    def runtime_identity(self, request: Any) -> InternalSurfaceResponse: ...


__all__ = ["InternalSurfaceResponse", "InternalSurfaceService"]
