"""Endpoint execution context passed as `self` to HTTP handlers."""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Optional, cast

from stackemic.embeddings.proxy import Embeddings
from stackemic.vectors.proxy import Vectors
from stackemic.workers import current_worker

from ..contracts.applications import ApplicationRegistry
from ..contracts.cancellation import ExecutionCancellation
from ..contracts.config import RouteSpec
from ..errors import UnavailableInWorkerError
from ..identity.ownership import EndpointOwnership, resolve_endpoint_ownership
from ..identity.tenancy import current_tenant
from ..models.watch_targets import Folder, dynamic_target_id, watcher_registry_key
from ..session.proxy import Session
from .capabilities import AuthCapability, EndpointCapabilities
from .services import get_endpoint_context_service_accessors
from .values import Ctx

RequestLike = Any
TransactionCallbacks = Any
JobExecutionContext = Any
Lease = Any
EventsAPI = Any
FilesAPI = Any
LiveBus = Any
AuditAPI = Any
Stackemic = Any

_current_endpoint_context: ContextVar[Optional["EndpointContext"]] = ContextVar(
    "stackemic_current_endpoint_context",
    default=None,
)


class WatcherHandles:
    """Managed endpoint watcher namespace.

    Attribute access resolves route-scoped static watcher handles. ``sync`` owns
    dynamic watcher lifecycle for the active app runtime.
    """

    def __init__(
        self,
        handles: Mapping[str, Any],
        *,
        registry: Any = None,
        bind_callback: Callable[..., Any] | None = None,
        application_id: str | None = None,
    ) -> None:
        self._application_id = application_id
        self._handles = dict(handles)
        self._registry = registry
        self._bind_callback = bind_callback

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        if name in self._handles:
            return self._handles[name]
        raise AttributeError(f"'WatcherHandles' has no attribute '{name}'")

    def sync(
        self,
        namespace: str,
        targets: Mapping[str, str | Path | Folder],
        *,
        call: Callable[..., Any],
        payload: Mapping[str, Any] | Callable[..., Mapping[str, Any] | None] | None = None,
        poll_interval: float = 5.0,
        base_path: str | Path | Callable[[], str | Path | None] | None = None,
    ) -> dict[str, Any]:
        if self._registry is None:
            raise RuntimeError("No watcher registry is available for this endpoint context.")
        if not callable(self._bind_callback):
            raise RuntimeError("Dynamic watcher sync requires the RouteWatcher runtime plugin.")
        target_id = dynamic_target_id(self._application_id, call, payload)
        targets = {
            str(name): (
                replace(target, tenant=current_tenant())
                if isinstance(target, Folder) and target.tenant == "current"
                else target
            )
            for name, target in targets.items()
        }
        callbacks = {
            str(name): self._bind_callback(
                call=call,
                namespace=namespace,
                name=str(name),
                path=path,
                payload=payload,
            )
            for name, path in targets.items()
        }
        synced = cast(
            dict[str, Any],
            self._registry.sync(
                namespace,
                targets,
                poll_interval=poll_interval,
                base_path=base_path,
                callbacks=callbacks,
                application_id=self._application_id,
                target_ids={name: target_id for name in targets},
            ),
        )
        report = getattr(self._registry, "report_overlaps", None)
        if callable(report):
            report(boot=False)
        return synced


def _disabled_mcp_context() -> Ctx:
    return Ctx(
        {
            "enabled": False,
            "reason": "not_mcp_request",
            "client_name": None,
            "transport": None,
            "callable": None,
            "session": None,
            "headers": Ctx(),
            "metadata": Ctx(),
        }
    )


def set_current_endpoint_context(context: "EndpointContext") -> None:
    _current_endpoint_context.set(context)


def get_current_endpoint_context() -> Optional["EndpointContext"]:
    return _current_endpoint_context.get()


def clear_current_endpoint_context() -> None:
    _current_endpoint_context.set(None)


def _refuse_watchers_in_pool() -> None:
    worker = current_worker()
    if worker is not None and worker.kind == "pool":
        raise UnavailableInWorkerError(
            "Watchers run only in the main process. Remove the endpoint from workers.py."
        )


@dataclass(frozen=True)
class EndpointContext:
    """
    Request-scoped context passed as the first endpoint argument (`self`).

    `self` is intentionally a runtime context object, not a model instance.
    Endpoint parameters after `self` represent only HTTP inputs.
    """

    app: Optional["Stackemic"]
    request: Optional[RequestLike]
    route_spec: RouteSpec
    _ctx: Ctx = field(default_factory=Ctx)
    _plugins: Ctx = field(default_factory=Ctx)
    _transaction: Optional["TransactionCallbacks"] = None
    _job: Optional["JobExecutionContext"] = None
    _lease: Optional["Lease"] = None
    _events: Optional["EventsAPI"] = None
    _audit: Optional["AuditAPI"] = None
    _capabilities: Optional["EndpointCapabilities"] = None
    _activation_identities: tuple[dict[str, str], ...] = ()
    _ownership: Optional[EndpointOwnership] = None
    _cancellation: Optional[ExecutionCancellation] = None

    @property
    def cancelled(self) -> bool:
        """True after the request deadline passes or the runtime requests a stop."""
        return self._cancellation is not None and self._cancellation.cancelled

    @property
    def remaining_seconds(self) -> Optional[float]:
        """Seconds left before the request deadline, or None without a deadline."""
        if self._cancellation is None:
            return None
        return self._cancellation.remaining_seconds

    def raise_if_cancelled(self) -> None:
        """Raise an ``Exception`` subclass at a safe point when the execution must stop."""
        if self._cancellation is not None:
            self._cancellation.raise_if_cancelled()

    @property
    def ctx(self) -> Ctx:
        return self._ctx

    @property
    def plugins(self) -> Ctx:
        return self._plugins

    @property
    def apps(self) -> Any:
        registry = getattr(self.app, "apps", None)
        if registry is None:
            return ApplicationRegistry()
        return registry

    @property
    def ownership(self) -> EndpointOwnership:
        if self._ownership is not None:
            return resolve_endpoint_ownership(
                app=self.app,
                route_spec=self.route_spec,
                state={
                    "tenant_id": self._ownership.tenant_id,
                    "workspace_id": self._ownership.workspace_id,
                    "principal_id": self._ownership.principal_id,
                },
                request=self.request,
            )
        state = getattr(getattr(self, "request", None), "state", None)
        stored = getattr(state, "stackemic_ownership", None)
        if isinstance(stored, EndpointOwnership):
            return stored
        return resolve_endpoint_ownership(
            app=self.app,
            route_spec=self.route_spec,
            state={},
            request=self.request,
        )

    def state_key(self, *parts: Any, prefix: str = "stackemic") -> str:
        return self.ownership.state_key(*parts, prefix=prefix)

    @property
    def activation_identities(self) -> tuple[dict[str, str], ...]:
        return tuple(dict(identity) for identity in self._activation_identities)

    @property
    def mcp(self) -> Ctx:
        plugin = self._plugins.get("mcp")
        if plugin is not None:
            return cast(Ctx, plugin)
        return _disabled_mcp_context()

    @property
    def capabilities(self) -> EndpointCapabilities:
        if self._capabilities is not None:
            return self._capabilities
        return EndpointCapabilities(
            auth=AuthCapability(name="auth", enabled=False, reason="not_configured"),
        )

    @property
    def auth(self) -> AuthCapability:
        return self.capabilities.auth

    @property
    def transaction(self) -> "TransactionCallbacks":
        if self._transaction is None:
            raise RuntimeError("No active managed transaction callbacks.")
        return self._transaction

    @property
    def jobs(self) -> Any:
        runtime = getattr(self.app, "jobs", None)
        if runtime is None:
            raise RuntimeError("Durable jobs are disabled. Pass jobs=JobsConfig(...) to Stackemic.")
        return runtime

    @property
    def network(self) -> Any:
        runtime = getattr(self.app, "network", None)
        if runtime is None:
            raise RuntimeError("Node network is disabled. Pass network=Network(...) to Stackemic.")
        return runtime.api

    @property
    def live(self) -> LiveBus:
        if self.app is None:
            raise RuntimeError("This endpoint runs without an application live bus.")
        return self.app.live

    @property
    def files(self) -> "FilesAPI":
        files = getattr(self.app, "files", None)
        if files is None:
            raise RuntimeError("This endpoint runs without an application files API.")
        return files

    @property
    def job(self) -> "JobExecutionContext":
        if self._job is None:
            raise RuntimeError("This endpoint is not executing as a durable job.")
        return self._job

    @property
    def leases(self) -> Any:
        """The lease API of the application."""
        leases = getattr(self.app, "leases", None)
        if leases is None:
            raise RuntimeError("This endpoint runs without an application lease API.")
        return leases

    @property
    def lease(self) -> "Lease":
        """The lease of the running @network method."""
        if self._lease is None:
            raise RuntimeError("This endpoint is not running as a @network method.")
        return self._lease

    @property
    def events(self) -> "EventsAPI":
        if self._events is not None:
            return self._events
        return get_endpoint_context_service_accessors().events()

    @property
    def audit(self) -> "AuditAPI":
        if self._audit is not None:
            return self._audit
        return get_endpoint_context_service_accessors().audit()

    @property
    def current_user(self) -> Any:
        request_user = None
        if self.request is not None:
            try:
                request_user = getattr(getattr(self.request, "state", None), "user", None)
            except Exception:
                request_user = None
        if request_user is not None:
            return request_user
        return None

    @property
    def watcher(self) -> Any:
        _refuse_watchers_in_pool()
        handles = self._watcher_handles()
        if "default" in handles:
            return handles["default"]
        raise AttributeError("watcher")

    @property
    def watchers(self) -> WatcherHandles:
        _refuse_watchers_in_pool()
        handles = self._watcher_handles()
        registry = self._watcher_registry()
        if handles or registry is not None:
            return WatcherHandles(
                handles,
                registry=registry,
                bind_callback=getattr(self.app, "_watcher_bind_callback", None),
                application_id=self.route_spec.application_id,
            )
        raise AttributeError("watchers")

    def _watcher_registry(self) -> Any:
        return getattr(self.app, "_watcher_registry", None)

    def _watcher_handles(self) -> dict[str, Any]:
        watcher_specs = self.route_spec.watchers
        if not isinstance(watcher_specs, dict) or not watcher_specs:
            return {}
        registry = self._watcher_registry()
        get_handle = getattr(registry, "get", None)
        if not callable(get_handle):
            return {}
        handles: dict[str, Any] = {}
        for name in watcher_specs:
            handle = get_handle(
                watcher_registry_key(
                    self.route_spec.application_id,
                    self.route_spec.owner_model_id,
                    self.route_spec.method_name,
                    str(name),
                )
            )
            if handle is not None:
                handles[str(name)] = handle
        return handles

    @property
    def session(self) -> Any:
        return Session.require_bound()

    @property
    def vectors(self) -> Any:
        return Vectors

    @property
    def embeddings(self) -> Any:
        return Embeddings

    @property
    def hotswaps(self) -> Any:
        if self.app is not None:
            registry = getattr(self.app, "_hotswap_registry", None)
            if registry is not None:
                return registry
        raise RuntimeError(
            "No hotswap registry available. Ensure Stackemic is configured "
            "with hotswap factory artefacts."
        )

    @property
    def factories(self) -> Any:
        if self.app is not None:
            service = getattr(self.app, "factories", None)
            if service is not None:
                return service
        raise RuntimeError("No Factory refresh service available outside a Stackemic application.")

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        plugin = self._plugins.get(name)
        if plugin is not None:
            return plugin
        raise AttributeError(name)


__all__ = [
    "EndpointContext",
    "WatcherHandles",
    "set_current_endpoint_context",
    "get_current_endpoint_context",
    "clear_current_endpoint_context",
]
