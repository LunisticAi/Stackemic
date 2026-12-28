from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, AsyncIterator, Awaitable, Callable, ClassVar

from .adapter import Adapter
from .context import AdapterContext
from .documentation import (
    AdapterDocumentationContribution,
    AdapterDocumentationResult,
    validate_adapter_documentation,
)
from .output import AdapterBuildResult, AdapterOutputKind

Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]


@asynccontextmanager
async def _empty_lifespan(_app: Any) -> AsyncIterator[None]:
    yield


@dataclass(frozen=True)
class _RuntimeMount:
    path: str
    app: Any


class RuntimeASGIApp:
    """Small ASGI host for explicit server-only and mount-only applications."""

    def __init__(self, lifespan: Callable[[Any], Any] | None = None) -> None:
        self.state = SimpleNamespace()
        self.routes: list[_RuntimeMount] = []
        self.router = SimpleNamespace(lifespan_context=lifespan or _empty_lifespan)
        self._middleware_specs: list[tuple[type[Any], tuple[Any, ...], dict[str, Any]]] = []
        self._middleware_stack: Callable[..., Any] | None = None

    def add_middleware(
        self,
        middleware_class: type[Any],
        *args: Any,
        **kwargs: Any,
    ) -> None:
        """Register ASGI middleware with Starlette-compatible wrapping order."""
        if not isinstance(middleware_class, type):
            raise TypeError("middleware_class must be a class.")
        if self._middleware_stack is not None:
            raise RuntimeError("Cannot add middleware after RuntimeASGIApp has started serving.")
        self._middleware_specs.insert(0, (middleware_class, args, dict(kwargs)))
        self._middleware_stack = None

    def mount(self, path: str, app: Any) -> None:
        normalized = "/" + str(path).strip("/")
        if normalized == "/":
            raise ValueError("RuntimeASGIApp mount path must not be root '/'.")
        if any(mount.path == normalized for mount in self.routes):
            raise ValueError(f"RuntimeASGIApp mount path '{normalized}' is already registered.")
        self.routes.append(_RuntimeMount(path=normalized, app=app))
        self.routes.sort(key=lambda mount: len(mount.path), reverse=True)

    async def __call__(self, scope: dict[str, Any], receive: Receive, send: Send) -> None:
        if self._middleware_stack is None:
            app: Callable[..., Any] = self._dispatch
            for middleware_class, args, kwargs in reversed(self._middleware_specs):
                app = middleware_class(app, *args, **kwargs)
            self._middleware_stack = app
        await self._middleware_stack(scope, receive, send)

    async def _dispatch(self, scope: dict[str, Any], receive: Receive, send: Send) -> None:
        scope_type = str(scope.get("type") or "")
        if scope_type == "lifespan":
            await self._lifespan(receive, send)
            return

        path = str(scope.get("path") or "")
        root_path = str(scope.get("root_path") or "")
        route_path = path
        if root_path and path.startswith(root_path):
            if path == root_path:
                route_path = ""
            elif path[len(root_path)] == "/":
                route_path = path[len(root_path) :]
        for mount in self.routes:
            if route_path == mount.path or route_path.startswith(f"{mount.path}/"):
                child_scope = dict(scope)
                child_scope["app_root_path"] = scope.get("app_root_path", root_path)
                child_scope["root_path"] = root_path + mount.path
                if route_path == mount.path:
                    child_scope["path"] = path + "/"
                    child_scope["raw_path"] = child_scope["path"].encode("utf-8")
                await mount.app(child_scope, receive, send)
                return

        if scope_type == "http":
            await send(
                {
                    "type": "http.response.start",
                    "status": 404,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send({"type": "http.response.body", "body": b'{"detail":"Not Found"}'})
            return
        if scope_type == "websocket":
            await send({"type": "websocket.close", "code": 1000})

    async def _lifespan(self, receive: Receive, send: Send) -> None:
        manager = self.router.lifespan_context(self)
        started = False
        while True:
            message = await receive()
            message_type = message.get("type")
            if message_type == "lifespan.startup":
                try:
                    await manager.__aenter__()
                except BaseException as exc:
                    await send({"type": "lifespan.startup.failed", "message": str(exc)})
                    return
                started = True
                await send({"type": "lifespan.startup.complete"})
                continue
            if message_type == "lifespan.shutdown":
                try:
                    if started:
                        await manager.__aexit__(None, None, None)
                except BaseException as exc:
                    await send({"type": "lifespan.shutdown.failed", "message": str(exc)})
                    return
                await send({"type": "lifespan.shutdown.complete"})
                return


class RuntimeASGIAdapter(Adapter):
    """Internal ASGI host used when explicit adapters provide no ASGI output."""

    name = "runtime"
    interface_name = ""
    output_kind: ClassVar[AdapterOutputKind] = "asgi"

    def build(self, ctx: AdapterContext) -> AdapterBuildResult:
        def project(_context: Any) -> AdapterDocumentationResult:
            document = {
                "version": 1,
                "output_name": ctx.output_name,
                "adapter_name": ctx.adapter_name,
                "title": "Internal ASGI host",
                "description": ("Owns lifespan and internal hosting; publishes no model routes."),
                "status": "configured",
                "catalog_scope": "managed",
                "packages": [],
                "requirements": [],
                "surfaces": [],
                "entities": [],
            }
            return AdapterDocumentationResult(
                validate_adapter_documentation(
                    document,
                    output_name=ctx.output_name,
                    adapter_name=ctx.adapter_name,
                    route_endpoint_ids={},
                    plugin_ids={},
                )
            )

        return AdapterBuildResult(
            target=RuntimeASGIApp(ctx.lifespan),
            documentation=AdapterDocumentationContribution(project),
            metadata={"internal": True, "purpose": "adapter-host"},
        )


__all__ = ["RuntimeASGIAdapter", "RuntimeASGIApp"]
