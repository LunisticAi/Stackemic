"""Endpoint-owned startup for application services."""

from __future__ import annotations

import inspect
import threading
import time
from collections.abc import MutableMapping
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping

import anyio

from stackemic.core.errors import EndpointAutostartError, RequestTimeoutError, StackemicError
from stackemic.core.execution.contracts import ExecutionRequest
from stackemic.core.identity.tenancy import current_tenant

from .context import resolve_app_ctx

_VALID_SCOPES = frozenset({"root", "application", "tenant", "workspace", "principal"})
_ActivationKey = tuple[str, str, str, str, str]
MAX_WORKSPACE_ACTIVATIONS = 64


class ActivationLimitError(StackemicError, RuntimeError):
    """Too many busy workspace-scoped service activations exist at once."""

    status = 429
    code = "endpoint_activation_limit"


@dataclass
class _ActivationState:
    status: str = "dormant"
    service: Any = None
    failure: BaseException | None = None
    completed: threading.Event = field(default_factory=threading.Event)
    active_leases: int = 0
    last_used: float = 0.0


class EndpointActivationLease:
    def __init__(self, registry: "EndpointActivationRegistry", keys: tuple[_ActivationKey, ...]):
        self._registry = registry
        self._keys = keys
        self._released = False

    @property
    def identities(self) -> tuple[dict[str, str], ...]:
        return tuple(self._registry.identity(key) for key in self._keys)

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._registry._release(self._keys)


class EndpointActivationRegistry:
    """Start named services once inside explicit runtime identity scopes."""

    def __init__(self, app: Any | None, routes: Iterable[Any] = ()) -> None:
        self._app = app
        self._lock = threading.RLock()
        self._states: dict[_ActivationKey, _ActivationState] = {}
        self._start_order: list[_ActivationKey] = []
        self._closed = False
        for route in routes:
            scope = self._scope(route)
            if scope not in {"root", "application"}:
                continue
            application = self._application_key(route)
            value = "root" if scope == "root" else application
            for service in tuple(getattr(route, "autostart", ()) or ()):
                self._states.setdefault(
                    self._key(route, scope, value, str(service)), _ActivationState()
                )

    def _project_key(self) -> str:
        project_ref = getattr(self._app, "runtime_project_ref", None)
        return str(
            getattr(project_ref, "key", "")
            or getattr(self._app, "project_key", "")
            or getattr(self._app, "name", "")
            or "root"
        )

    @staticmethod
    def _application_key(route_spec: Any) -> str:
        return str(getattr(route_spec, "application_id", "") or "root")

    @staticmethod
    def _scope(route_spec: Any) -> str:
        scope = str(getattr(route_spec, "autostart_scope", "application") or "application")
        if scope not in _VALID_SCOPES:
            raise EndpointAutostartError(
                f"Unsupported endpoint autostart scope '{scope}'.",
                code="endpoint_autostart_scope_invalid",
            )
        return scope

    def _scope_value(self, request: Any, route_spec: Any, scope: str) -> str:
        if scope == "root":
            return "root"
        if scope == "application":
            return self._application_key(route_spec)
        state = getattr(request, "state", {}) or {}
        transport = getattr(request, "transport_request", None)
        transport_state = getattr(transport, "state", None)
        if scope == "tenant":
            value = state.get("tenant_id") or current_tenant()
            value = value or getattr(transport_state, "tenant_id", None)
        elif scope == "workspace":
            value = state.get("workspace_id") or getattr(transport_state, "workspace_id", None)
        else:
            value = state.get("principal_id") or getattr(transport_state, "principal_id", None)
            user = getattr(transport_state, "user", None)
            value = value or getattr(user, "id", None)
        normalized = str(value or "").strip()
        if not normalized:
            raise EndpointAutostartError(
                f"Autostart scope '{scope}' requires an authenticated {scope} identity.",
                code="endpoint_autostart_identity_missing",
                details={"scope": scope, "application": self._application_key(route_spec)},
            )
        return normalized

    def _key(self, route_spec: Any, scope: str, value: str, service: str) -> _ActivationKey:
        application = "root" if scope == "root" else self._application_key(route_spec)
        return (self._project_key(), application, scope, value, service)

    @staticmethod
    def identity(key: _ActivationKey) -> dict[str, str]:
        project, application, scope, value, service = key
        return {
            "project_key": project,
            "application_id": application,
            "scope": scope,
            "scope_value": value,
            "service": service,
        }

    def _service(self, request: Any, route_spec: Any, name: str) -> Any:
        if name in {"watchers", "route_watcher"} and not getattr(route_spec, "watchers", None):
            raise EndpointAutostartError(
                "Watcher autostart requires watcher metadata on the owning endpoint.",
                code="endpoint_autostart_unavailable",
                details={"service": name, "application": self._application_key(route_spec)},
            )
        app_ctx = resolve_app_ctx(app=self._app, execution_request=request, route_spec=route_spec)
        service = app_ctx.get(name) if isinstance(app_ctx, Mapping) else None
        if service is None:
            services = getattr(self._app, "_endpoint_services", None)
            if isinstance(services, Mapping):
                service = services.get((self._application_key(route_spec), name))
                service = service or services.get(name)
        if service is None and name == "jobs":
            service = getattr(self._app, "jobs", None)
        if service is None and name in {"watchers", "route_watcher"}:
            service = getattr(self._app, "_watcher_registry", None)
        if service is None or not callable(getattr(service, "start", None)):
            raise EndpointAutostartError(
                f"Autostart service '{name}' is unavailable or has no start().",
                code="endpoint_autostart_unavailable",
                details={"service": name, "application": self._application_key(route_spec)},
            )
        return service

    async def ensure_route_ready(self, request: Any, route_spec: Any, *, deadline: float) -> None:
        await self._activate(request, route_spec, deadline=deadline, lease=False)

    async def acquire_route(
        self, request: Any, route_spec: Any, *, deadline: float
    ) -> EndpointActivationLease:
        keys = await self._activate(request, route_spec, deadline=deadline, lease=True)
        return EndpointActivationLease(self, keys)

    async def _activate(
        self, request: Any, route_spec: Any, *, deadline: float, lease: bool
    ) -> tuple[_ActivationKey, ...]:
        scope = self._scope(route_spec)
        value = self._scope_value(request, route_spec, scope)
        keys: list[_ActivationKey] = []
        for name in tuple(getattr(route_spec, "autostart", ()) or ()):
            if name == "jobs":
                continue
            service = self._service(request, route_spec, name)
            key = self._key(route_spec, scope, value, name)
            await self._ensure_ready(key=key, service=service, deadline=deadline)
            keys.append(key)
        with self._lock:
            now = time.monotonic()
            for key in keys:
                state = self._states[key]
                state.last_used = now
                if lease:
                    state.active_leases += 1
        return tuple(keys)

    async def _ensure_ready(self, *, key: _ActivationKey, service: Any, deadline: float) -> None:
        state = await self._claim_start(key=key, service=service, deadline=deadline)
        if state is None:
            return
        try:
            await self._invoke_lifecycle(service.start)
        except BaseException as exc:
            # Read the deadline before cleanup, so a slow stop cannot hide a real failure.
            deadline_passed = time.monotonic() >= deadline
            cleanup_failure: BaseException | None = None
            stop = getattr(service, "stop", None)
            if callable(stop):
                try:
                    with anyio.CancelScope(shield=True):
                        await self._invoke_lifecycle(stop)
                except BaseException as stop_exc:
                    cleanup_failure = stop_exc
            cancelled = isinstance(exc, anyio.get_cancelled_exc_class())
            # The request deadline stops a start without proving the service broken,
            # but a service that did not stop cleanly must not start again.
            stopped_by_deadline = cancelled or deadline_passed
            interrupted = stopped_by_deadline and cleanup_failure is None
            with self._lock:
                if interrupted:
                    state.status = "dormant"
                    state.service = None
                    state.failure = None
                else:
                    state.failure = cleanup_failure if stopped_by_deadline else exc
                    state.status = "failed"
                state.completed.set()
            if cancelled:
                raise
            if interrupted:
                raise RequestTimeoutError(
                    f"Request deadline passed while autostart service '{key[4]}' was starting.",
                    details={"service": key[4]},
                ) from exc
            error = self._failed_error(key, exc)
            if cleanup_failure is not None:
                error.details["cleanup_failure_type"] = type(cleanup_failure).__name__
            raise error from exc

        with self._lock:
            state.status = "ready"
            self._start_order.append(key)
            state.completed.set()

    def _exceeds_workspace_limit(self, key: _ActivationKey) -> bool:
        """Return True when a new workspace-scoped key would pass the activation cap."""
        if key[2] != "workspace":
            return False
        workspace_keys = sum(1 for existing in self._states if existing[2] == "workspace")
        return workspace_keys >= MAX_WORKSPACE_ACTIVATIONS

    @staticmethod
    def _idle(state: _ActivationState) -> bool:
        # A failed service stays recorded: it did not stop cleanly and must not start again.
        return state.active_leases == 0 and state.status in {"ready", "dormant"}

    def _claim_eviction(self) -> tuple[_ActivationKey, _ActivationState, bool] | None:
        """Take the least recently used idle workspace entry out of the start order.

        Return the key, its state, and whether its service must stop: a service object that
        another live entry still uses keeps running. The caller holds the lock.
        """
        idle = [
            (state.last_used, key)
            for key, state in self._states.items()
            if key[2] == "workspace" and self._idle(state)
        ]
        if not idle:
            return None
        _, key = min(idle)
        state = self._states[key]
        if key in self._start_order:
            self._start_order.remove(key)
        shared = state.service is None or any(
            other is not state
            and other.service is state.service
            and other.status in {"starting", "ready"}
            for other in self._states.values()
        )
        must_stop = state.status == "ready" and not shared
        state.status = "stopping"
        state.completed.clear()
        return key, state, must_stop

    async def _evict(self, key: _ActivationKey, state: _ActivationState, must_stop: bool) -> None:
        """Stop an evicted workspace service when it is its own, then forget the entry.

        A service that does not stop cleanly stays recorded as failed and keeps its place under
        the cap. The caller does not see that failure: it belongs to another workspace.
        """
        try:
            stop = getattr(state.service, "stop", None)
            if must_stop and callable(stop):
                with anyio.CancelScope(shield=True):
                    await self._invoke_lifecycle(stop)
        except Exception as exc:
            with self._lock:
                state.status = "failed"
                state.failure = exc
                state.completed.set()
            return
        with self._lock:
            del self._states[key]
            state.completed.set()

    async def _claim_start(
        self, *, key: _ActivationKey, service: Any, deadline: float
    ) -> _ActivationState | None:
        """Return the state this call must start, or None when the service is ready."""
        while True:
            eviction: tuple[_ActivationKey, _ActivationState, bool] | None = None
            with self._lock:
                if self._closed:
                    raise EndpointAutostartError("Endpoint autostart is shutting down.")
                state = self._states.get(key)
                if state is None or (state.status == "dormant" and state.service is None):
                    if time.monotonic() >= deadline:
                        raise RequestTimeoutError(
                            f"Request deadline passed before autostart service '{key[4]}' "
                            "could start.",
                            details={"service": key[4]},
                        )
                    if state is None and self._exceeds_workspace_limit(key):
                        # Busy workspaces count toward the cap; the least recently used idle
                        # one leaves to make room.
                        eviction = self._claim_eviction()
                        if eviction is None:
                            raise ActivationLimitError("too many workspace activations")
                    else:
                        state = state or _ActivationState()
                        state.status = "starting"
                        state.service = service
                        state.completed.clear()
                        self._states[key] = state
                        return state
                elif state.service is not service and state.status != "stopping":
                    raise EndpointAutostartError(
                        f"Autostart service '{key[4]}' changed identity inside application "
                        f"'{key[1]}'.",
                        code="endpoint_autostart_conflict",
                    )
                elif state.status == "ready":
                    return None
                elif state.status == "failed":
                    raise self._failed_error(key, state.failure)

            if eviction is not None:
                await self._evict(*eviction)
                continue

            remaining = max(deadline - time.monotonic(), 0.0)
            assert state is not None
            completed = await anyio.to_thread.run_sync(
                state.completed.wait, remaining, abandon_on_cancel=True
            )
            if not completed:
                raise RequestTimeoutError(
                    f"Request deadline passed while autostart service '{key[4]}' was starting.",
                    details={"service": key[4]},
                )
            # The owner finished, failed, or left the service dormant after its own
            # request deadline. The next pass reads which, and can claim the start.

    @staticmethod
    def _failed_error(key: _ActivationKey, failure: BaseException | None) -> EndpointAutostartError:
        return EndpointAutostartError(
            f"Autostart service '{key[4]}' failed to start.",
            details={
                "project_key": key[0],
                "service": key[4],
                "application": key[1],
                "scope": key[2],
                "scope_value": key[3],
                "failure_type": type(failure).__name__ if failure is not None else None,
            },
        )

    @staticmethod
    async def _invoke_lifecycle(method: Any) -> None:
        result = (
            method()
            if inspect.iscoroutinefunction(method)
            else await anyio.to_thread.run_sync(method)
        )
        if inspect.isawaitable(result):
            await result

    def _release(self, keys: tuple[_ActivationKey, ...]) -> None:
        with self._lock:
            for key in keys:
                state = self._states.get(key)
                if state is not None:
                    state.active_leases = max(0, state.active_leases - 1)

    async def shutdown(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            starting = tuple(
                state.completed for state in self._states.values() if state.status == "starting"
            )
        for completed in starting:
            await anyio.to_thread.run_sync(completed.wait, abandon_on_cancel=True)
        with self._lock:
            keys = tuple(reversed(self._start_order))
        first_failure: BaseException | None = None
        for key in keys:
            with self._lock:
                state = self._states[key]
                state.status = "stopping"
            stop = getattr(state.service, "stop", None)
            if callable(stop):
                try:
                    await self._invoke_lifecycle(stop)
                except BaseException as exc:
                    first_failure = first_failure or exc
                    with self._lock:
                        state.status = "failed"
                        state.failure = exc
                    continue
            with self._lock:
                state.status = "dormant"
                state.active_leases = 0
        if first_failure is not None:
            raise first_failure

    def snapshot(self) -> dict[str, dict[str, str | int | None]]:
        with self._lock:
            snapshot = {
                f"{application}:{scope}:{value}:{service}": {
                    "project_key": project,
                    "application": application,
                    "service": service,
                    "scope": scope,
                    "scope_value": value,
                    "status": state.status,
                    "failure_type": type(state.failure).__name__ if state.failure else None,
                    "active_leases": state.active_leases,
                }
                for (project, application, scope, value, service), state in sorted(
                    self._states.items()
                )
            }
        jobs = getattr(self._app, "jobs", None)
        if jobs is not None:
            key = "root:application:root:jobs"
            if key in snapshot:
                raw = str(getattr(getattr(jobs, "state", None), "value", "new"))
                snapshot[key]["status"] = {
                    "new": "dormant",
                    "starting": "starting",
                    "running": "ready",
                    "stopping": "stopping",
                    "stopped": "dormant",
                    "failed": "failed",
                }.get(raw, raw)
        return snapshot


def bind_activation_identities(
    request: ExecutionRequest,
    lease: EndpointActivationLease,
) -> ExecutionRequest:
    """Attach activation identities to request and transport state."""
    identities = tuple(dict(identity) for identity in lease.identities)
    state = {**dict(request.state), "activation_identities": identities}
    transport_state = getattr(request.transport_request, "state", None)
    if isinstance(transport_state, MutableMapping):
        transport_state["stackemic_activation_identities"] = identities
        if identities:
            transport_state["project_key"] = identities[0]["project_key"]
    elif transport_state is not None:
        setattr(transport_state, "stackemic_activation_identities", identities)
        if identities:
            setattr(transport_state, "project_key", identities[0]["project_key"])
    return replace(request, state=state)


__all__ = [
    "EndpointActivationLease",
    "EndpointActivationRegistry",
    "bind_activation_identities",
]
