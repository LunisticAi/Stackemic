from __future__ import annotations

import inspect
import threading
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

from stackemic.core.models.watch_targets import Folder, watcher_registry_key
from stackemic.plugins.sdk import PluginContext, PluginContribution
from stackemic.runtime.http.request_logging import RequestIdMiddleware, RequestLoggingMiddleware
from stackemic.runtime.http.security_headers import SecureHeaders
from stackemic.runtime.serve.live.delivery import DeliveryDeferred
from stackemic.runtime.serve.live.folders import FolderWatcherEvent, ScanKey
from stackemic.runtime.serve.live.watch_lease import WatchLease, require_network_scope
from stackemic.runtime.serve.live.watchers import WatcherEvent, WatcherRegistry


class RequestId:
    name = "request_id"

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(middlewares=((RequestIdMiddleware, {}),))


class RequestLogging:
    name = "request_logging"

    def __init__(self, options: dict[str, Any] | None = None) -> None:
        self._options = dict(options or {})

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(middlewares=((RequestLoggingMiddleware, dict(self._options)),))


class _NetworkGates:
    """The watcher leases of one application, by watcher registry name."""

    def __init__(self) -> None:
        self._gates: dict[str, WatchLease] = {}
        self._lock = threading.Lock()

    def allows(self, app: Any, identity: str) -> bool:
        with self._lock:
            gate = self._gates.setdefault(identity, WatchLease(app, identity))
        return gate.holds()

    def release(self, identity: str) -> None:
        with self._lock:
            gate = self._gates.pop(identity, None)
        if gate is not None:
            gate.release()


class RouteWatcher:
    name = "route_watcher"

    def build(self, ctx: PluginContext) -> PluginContribution:
        registry = WatcherRegistry()
        gates = _NetworkGates()
        registry.set_folder_stop_hook(gates.release)

        def _register_routes(app: Any, scope: Any) -> None:
            registry.set_base_path(lambda: _project_root(app))
            setattr(app, "_watcher_registry", registry)
            setattr(
                app,
                "_watcher_bind_callback",
                lambda **kwargs: _bind_dynamic_watcher_callback(app, gates=gates, **kwargs),
            )
            registry.set_folder_resolver(lambda folder: _folder_key(app, folder))
            registry.set_loader(lambda: _register_declared_watchers(registry, app, gates))

        @asynccontextmanager
        async def _lifespan(_app: Any) -> AsyncIterator[None]:
            from stackemic.runtime.serve.execution.services import endpoint_service_is_lazy
            from stackemic.workers import current_worker

            if current_worker() is not None:
                yield
                return
            registry.ensure_loaded()

            if endpoint_service_is_lazy(
                _app, "watchers", application_id=None
            ) or endpoint_service_is_lazy(_app, "route_watcher", application_id=None):
                yield
                return
            registry.start_all()
            try:
                yield
            finally:
                registry.stop_all()

        return PluginContribution(
            runtime_initializers=(_register_routes,),
            lifespan=(_lifespan,),
        )


def _register_declared_watchers(registry: WatcherRegistry, app: Any, gates: _NetworkGates) -> None:
    for route in app.config.iter_routes():
        if route.watchers:
            _register_spec_watchers(registry, route, app, gates, trigger=False)
    for spec in app._managed_execution.private_registry.all():
        if spec.watchers:
            _register_spec_watchers(registry, spec, app, gates, trigger=True)
    registry.report_overlaps(boot=True)


def _static_tenant(folder: Folder) -> str | None:
    return folder.tenant if isinstance(folder.tenant, str) and folder.tenant != "current" else None


def _folder_key(app: Any, folder: Folder) -> ScanKey:
    return ScanKey(*app.files.watch_root(folder.location, folder.path, _static_tenant(folder)))


def _register_spec_watchers(
    registry: WatcherRegistry,
    spec: Any,
    app: Any,
    gates: _NetworkGates,
    *,
    trigger: bool,
) -> None:
    watchers = dict(spec.watchers)
    for name, path in watchers.items():
        if isinstance(path, Folder) and path.scope == "network":
            require_network_scope(app)
        qualified = watcher_registry_key(
            spec.application_id, spec.owner_model_id, spec.method_name, str(name)
        )

        def _on_change(
            event: WatcherEvent | FolderWatcherEvent,
            *,
            bound: Any = spec,
            declared: Any = path,
        ) -> Any:
            if (
                isinstance(declared, Folder)
                and declared.scope == "network"
                and not gates.allows(app, event.name)
            ):
                raise DeliveryDeferred()
            return _invoke_watched_method(
                app,
                call=bound.handler,
                owner=bound.owner,
                method_name=bound.method_name,
                watchers=bound.watchers,
                event=event,
                tenant=_static_tenant(declared) if isinstance(declared, Folder) else None,
            )

        registry.register(
            qualified,
            path if isinstance(path, Folder) else str(path),
            base_path=lambda: _project_root(app),
            on_change=_on_change if trigger else None,
            target_id=(
                f"{spec.application_id or 'root'}/{spec.owner_model_id}.{spec.method_name}"
                if trigger
                else None
            ),
        )


def _project_root(app: Any) -> Path | None:
    project_root = getattr(app, "project_root", None)
    if project_root is None:
        return None
    return Path(project_root)


def _invoke_watched_method(
    app: Any,
    *,
    call: Callable[..., Any],
    owner: str,
    method_name: str,
    watchers: Mapping[str, str | Folder],
    event: WatcherEvent | FolderWatcherEvent,
    tenant: str | None = None,
) -> Any:
    ctx: dict[str, Any] = {
        "watcher_event": event,
        "watcher_owner": owner,
        "watcher_method": method_name,
        "watchers": dict(watchers),
    }
    if tenant is not None:
        ctx["watcher_tenant"] = tenant
    return app._managed_execution.dispatch_callable(call, {}, ctx=ctx)


def _bind_dynamic_watcher_callback(
    app: Any,
    *,
    gates: _NetworkGates,
    call: Callable[..., Any],
    namespace: str,
    name: str,
    path: str | Path | Folder,
    payload: Mapping[str, Any] | Callable[..., Mapping[str, Any] | None] | None = None,
) -> Callable[[WatcherEvent | FolderWatcherEvent], Any]:
    tenant = _static_tenant(path) if isinstance(path, Folder) else None
    network = isinstance(path, Folder) and path.scope == "network"
    if network:
        require_network_scope(app)

    def _on_change(event: WatcherEvent | FolderWatcherEvent) -> Any:
        if network and not gates.allows(app, event.name):
            raise DeliveryDeferred()
        ctx: dict[str, Any] = {
            "watcher_event": event,
            "watcher_namespace": namespace,
            "watcher_key": name,
            "watcher_registry_name": event.name,
            "watcher_path": event.path,
        }
        if tenant is not None:
            ctx["watcher_tenant"] = tenant
        return app._managed_execution.dispatch_callable(
            call,
            _resolve_dynamic_payload(
                payload,
                event=event,
                namespace=namespace,
                name=name,
                path=path,
            ),
            ctx=ctx,
        )

    return _on_change


def _resolve_dynamic_payload(
    payload: Mapping[str, Any] | Callable[..., Mapping[str, Any] | None] | None,
    *,
    event: WatcherEvent | FolderWatcherEvent,
    namespace: str,
    name: str,
    path: str | Path | Folder,
) -> dict[str, Any]:
    if payload is None:
        return {}
    if isinstance(payload, Mapping):
        return dict(payload)
    if not callable(payload):
        raise TypeError("Dynamic watcher payload must be a mapping, callable, or None.")

    available = {
        "event": event,
        "namespace": namespace,
        "name": name,
        "path": path,
    }
    try:
        signature = inspect.signature(payload)
    except (TypeError, ValueError):
        rendered = payload(**available)
    else:
        parameters = signature.parameters.values()
        accepts_kwargs = any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters
        )
        if accepts_kwargs:
            rendered = payload(**available)
        else:
            parameters = signature.parameters.values()
            rendered = payload(
                **{
                    parameter.name: available[parameter.name]
                    for parameter in parameters
                    if parameter.name in available
                    and parameter.kind
                    in (
                        inspect.Parameter.POSITIONAL_OR_KEYWORD,
                        inspect.Parameter.KEYWORD_ONLY,
                    )
                }
            )
    if rendered is None:
        return {}
    if not isinstance(rendered, Mapping):
        raise TypeError("Dynamic watcher payload callable must return a mapping or None.")
    return dict(rendered)


def default_app_plugins(request_logging: bool | dict[str, Any]) -> tuple[Any, ...]:
    if request_logging is False:
        return (SecureHeaders(), RequestId(), RouteWatcher())
    if request_logging is True:
        return (SecureHeaders(), RequestLogging(), RequestId(), RouteWatcher())
    if isinstance(request_logging, dict):
        return (
            SecureHeaders(),
            RequestLogging(dict(request_logging)),
            RequestId(),
            RouteWatcher(),
        )
    raise TypeError("`request_logging` must be bool or dict.")


__all__ = [
    "RequestId",
    "RequestLogging",
    "RouteWatcher",
    "SecureHeaders",
    "default_app_plugins",
]
