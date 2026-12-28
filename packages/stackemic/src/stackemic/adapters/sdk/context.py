from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Protocol

from ...core.contracts.config import ConfigGraph, RouteSpec
from ...core.execution.contracts import (
    ExecutionFile,
    ExecutionRequest,
    ExecutionResult,
    ExecutionStream,
    WebSocketCloseOutcome,
)
from ...core.identity.project import RuntimeProjectRef
from .bindings import RuntimeBindings
from .declarations import ResolvedInterfaceRoute, ResolvedInterfaceSurface
from .internal_surface.service import InternalSurfaceService
from .refresh import FactoryRoutes
from .vector_metadata import VectorRuntimeMetadata


class RouteExecutorProtocol(Protocol):
    async def execute(
        self, request: ExecutionRequest
    ) -> ExecutionResult | ExecutionStream | ExecutionFile: ...

    async def ensure_route_ready(
        self,
        request: ExecutionRequest,
        route_spec: RouteSpec,
        *,
        deadline: float,
    ) -> None: ...


class WebSocketExecutorProtocol(Protocol):
    async def execute(
        self,
        request: ExecutionRequest,
        connection: Any,
    ) -> WebSocketCloseOutcome | None: ...


@dataclass(frozen=True)
class AdapterContext:
    app_name: str
    adapter_name: str
    output_name: str
    is_primary: bool
    config: ConfigGraph
    routes: tuple[RouteSpec, ...]
    bindings: RuntimeBindings
    executor: RouteExecutorProtocol
    debug_errors: bool
    default_max_body_bytes: int
    runtime_tools: Any
    runtime_project_ref: RuntimeProjectRef
    internal_surfaces: InternalSurfaceService
    runtime_origin: str | None = None
    mode: str = "dev"
    adapter_extensions: Mapping[str, tuple[Any, ...]] = field(default_factory=dict)
    interface_routes: Mapping[str, tuple[ResolvedInterfaceRoute, ...]] = field(default_factory=dict)
    interface_surfaces: Mapping[str, tuple[ResolvedInterfaceSurface, ...]] = field(
        default_factory=dict
    )
    lifespan: Callable[..., Any] | None = None
    vectors: tuple[VectorRuntimeMetadata, ...] = ()
    runtime_status: Callable[[], str] | None = None
    websocket_executor: WebSocketExecutorProtocol | None = None
    factories: tuple[FactoryRoutes, ...] = ()

    @property
    def refreshable_factory_routes(self) -> Mapping[str, frozenset[str]]:
        """Route ids of each refreshable Factory, by Factory key."""

        return {factory.key: factory.route_ids for factory in self.factories if factory.refreshable}
