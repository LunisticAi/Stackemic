from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator, Callable, Iterable, cast

from stackemic.adapters.sdk.bindings import RuntimeBindings
from stackemic.adapters.sdk.context import AdapterContext
from stackemic.adapters.sdk.internal_surface import (
    NO_CACHE_HEADERS,
    InternalSurfaceResponse,
    InternalSurfaceService,
    runtime_tools_guard_response,
    stackemic_instance,
)
from stackemic.adapters.sdk.runtime_tools import is_runtime_tools_request_allowed
from stackemic.core.execution.contracts import ExecutionFile, ExecutionResult, ExecutionStream
from stackemic.core.identity.project import RuntimeProjectRef

from .adapter import Adapter
from .errors import execution_error_result
from .output import AdapterBuildResult


@dataclass(frozen=True)
class AdapterConformanceCase:
    adapter_factory: Callable[[], Adapter]
    client_factory: Callable[[Any], Any]
    supports_streaming: bool
    output_kind: str


@dataclass(frozen=True)
class ConformancePayload:
    name: str
    count: int


class _ConformanceInternalSurfaceService:
    def __init__(self, runtime_tools: Any = None) -> None:
        self.runtime_tools = runtime_tools

    def guard(
        self,
        route: str,
        request: Any,
        *,
        requires_health: bool = False,
    ) -> InternalSurfaceResponse | None:
        return runtime_tools_guard_response(
            route,
            request,
            self.runtime_tools,
            is_runtime_tools_request_allowed,
            requires_health=requires_health,
        )

    def health(self, request: Any) -> InternalSurfaceResponse:
        instance = stackemic_instance(request)
        return InternalSurfaceResponse(
            {
                "status": "ok",
                "name": getattr(instance, "name", None) or "stackemic",
                "version": "test",
                "activations": {},
                "sync_workers": {},
            },
            headers=dict(NO_CACHE_HEADERS),
        )

    async def readiness(self, _request: Any) -> InternalSurfaceResponse:
        return InternalSurfaceResponse(
            {"ok": True, "code": "ok"},
            headers=dict(NO_CACHE_HEADERS),
        )

    def artifacts(self, _request: Any) -> InternalSurfaceResponse:
        return InternalSurfaceResponse({})

    def devtools_view(self, _request: Any) -> InternalSurfaceResponse:
        return InternalSurfaceResponse({})

    def openapi(self, _request: Any) -> InternalSurfaceResponse:
        return InternalSurfaceResponse({})

    def runtime_identity(self, _request: Any) -> InternalSurfaceResponse:
        return InternalSurfaceResponse({})


def conformance_internal_surface_service(runtime_tools: Any = None) -> InternalSurfaceService:
    return _ConformanceInternalSurfaceService(runtime_tools)


class _ConformanceExecutor:
    def __init__(
        self, results: dict[str, ExecutionResult | ExecutionStream | ExecutionFile]
    ) -> None:
        self.results = results
        self.requests: list[Any] = []

    async def execute(self, request: Any) -> ExecutionResult | ExecutionStream | ExecutionFile:
        self.requests.append(request)
        # Conformance has no identity policy, so rejected input is reported at once.
        if request.input_error is not None:
            return execution_error_result(
                request.input_error, request.route_spec, debug_errors=False
            )
        return self.results[request.route_spec.method_name]


def is_adapter_instance(value: object) -> bool:
    return isinstance(value, Adapter)


def conformance_route_spec(
    *,
    method: str,
    path: str,
    method_name: str,
    owner: str = "items",
    route_id: str | None = None,
    max_body_bytes: int | None = None,
    stream: bool = False,
    returns_file: bool = False,
) -> Any:
    return SimpleNamespace(
        id=route_id or f"{owner}:{method}:{path}:{method_name}",
        returns_file=returns_file,
        owner=owner,
        method_name=method_name,
        path=path,
        http_method=method,
        options=SimpleNamespace(
            max_body_bytes=max_body_bytes,
            strict_body=False,
            strict_query=False,
            stream=stream,
        ),
        type_info=SimpleNamespace(parameters={}),
        doc={},
    )


def conformance_route_specs(*, supports_streaming: bool = True) -> tuple[Any, ...]:
    routes: list[Any] = [
        conformance_route_spec(method="GET", path="/items/{item_id}", method_name="read_item"),
        conformance_route_spec(method="POST", path="/items", method_name="create_item"),
        conformance_route_spec(method="GET", path="/restricted", method_name="restricted_item"),
        conformance_route_spec(method="GET", path="/payload", method_name="payload_item"),
    ]
    if supports_streaming:
        routes.append(
            conformance_route_spec(
                method="GET",
                path="/stream",
                method_name="stream_item",
                stream=True,
            )
        )
    return tuple(routes)


def conformance_results(
    *, supports_streaming: bool = True
) -> dict[str, ExecutionResult | ExecutionStream | ExecutionFile]:
    async def chunks() -> AsyncIterator[dict[str, int]]:
        yield {"n": 1}
        yield {"n": 2}

    results: dict[str, ExecutionResult | ExecutionStream | ExecutionFile] = {
        "read_item": ExecutionResult(status=200, data={"ok": True}),
        "create_item": ExecutionResult(status=201, data={"created": True}),
        "restricted_item": ExecutionResult(
            status=403,
            data={"detail": {"code": "permission_denied", "message": "Forbidden"}},
        ),
        "payload_item": ExecutionResult(
            status=200,
            data=ConformancePayload(name="widget", count=2),
        ),
    }
    if supports_streaming:
        results["stream_item"] = ExecutionStream(status=200, chunks=chunks())
    return results


def conformance_context(
    routes: Iterable[Any],
    executor: Any,
    *,
    adapter_name: str = "adapter",
    output_name: str = "http",
    is_primary: bool = True,
    backend_name: str = "adapter",
    runtime_tools: Any = None,
    mode: str = "dev",
    internal_surfaces: InternalSurfaceService | None = None,
) -> AdapterContext:
    bindings = RuntimeBindings(
        session_dependency=None,
        policy_engine=None,
        events_api=None,
        audit_api=None,
        handler_wrappers=(),
        error_mapper=None,
        backend_name=backend_name,
    )
    return AdapterContext(
        app_name="demo",
        adapter_name=adapter_name,
        output_name=output_name,
        is_primary=is_primary,
        config=cast(Any, SimpleNamespace()),
        routes=cast(Any, tuple(routes)),
        bindings=bindings,
        executor=executor,
        debug_errors=False,
        default_max_body_bytes=1024,
        runtime_tools=runtime_tools,
        runtime_project_ref=RuntimeProjectRef(key="demo", project_root=Path.cwd().resolve()),
        internal_surfaces=(
            internal_surfaces
            if internal_surfaces is not None
            else conformance_internal_surface_service(runtime_tools)
        ),
        mode=mode,
        lifespan=None,
    )


def build_conformance_app(
    adapter: Adapter,
    *,
    routes: Iterable[SimpleNamespace] | None = None,
    results: dict[str, ExecutionResult | ExecutionStream | ExecutionFile] | None = None,
    supports_streaming: bool = True,
    backend_name: str = "adapter",
    runtime_tools: Any = None,
    output_name: str | None = None,
) -> tuple[Any, _ConformanceExecutor, tuple[Any, ...]]:
    route_specs = (
        tuple(routes)
        if routes is not None
        else conformance_route_specs(supports_streaming=supports_streaming)
    )
    executor = _ConformanceExecutor(
        results or conformance_results(supports_streaming=supports_streaming)
    )
    resolved_output_name = output_name or adapter.name
    context = conformance_context(
        route_specs,
        executor,
        adapter_name=adapter.name,
        output_name=resolved_output_name,
        is_primary=adapter.output_kind == "asgi",
        backend_name=backend_name,
        runtime_tools=runtime_tools,
    )
    result = adapter.build(context)
    if not isinstance(result, AdapterBuildResult):
        raise TypeError("adapter.build(ctx) must return AdapterBuildResult.")
    return result.target, executor, route_specs
