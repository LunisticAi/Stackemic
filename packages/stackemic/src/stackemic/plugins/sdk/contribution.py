from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Literal, Mapping, Protocol, TypeAlias

from sqlalchemy import Table

from stackemic.access import AccessError, validate_permission_name
from stackemic.core.contracts.changes import RowChange
from stackemic.core.contracts.requirements import Requirement
from stackemic.mesh.leases import Lease, validate_network_task_name, validate_ttl
from stackemic.mesh.scope import DATA_SCOPES, DataScope, validate_network_task_scope

from .client_surfaces import ClientSurfaceContribution

PolicyDefaults: TypeAlias = Mapping[str, Any]
PolicyPluginEntry: TypeAlias = Any
MiddlewareSpec: TypeAlias = tuple[type[Any], dict[str, Any]]
ExceptionHandlerMap: TypeAlias = Mapping[type[Exception], Callable[..., Any]]
HandlerWrapper: TypeAlias = Callable[[Callable[..., Any], Any], Callable[..., Any]]
RuntimeInitializer: TypeAlias = Callable[[Any, Any], Any]


class PrivateMethodInvoker(Protocol):
    """Least-privilege plugin interface for declared mounted private methods."""

    async def invoke(
        self,
        method: Callable[..., Any],
        payload: Mapping[str, Any],
        *,
        request_id: str | None = None,
    ) -> Any: ...

    def run(
        self,
        method: Callable[..., Any],
        payload: Mapping[str, Any],
        *,
        request_id: str | None = None,
    ) -> Any: ...


@dataclass(frozen=True)
class PrivateMethodBinding:
    """Declarative request for an exact set of mounted private methods."""

    methods: tuple[Callable[..., Any], ...]
    bind: Callable[[PrivateMethodInvoker], Any]
    allow_cross_scope: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.methods, tuple):
            raise TypeError("PrivateMethodBinding.methods must be a tuple.")
        if not self.methods:
            raise ValueError("PrivateMethodBinding.methods must not be empty.")
        if any(not callable(method) for method in self.methods):
            raise TypeError("PrivateMethodBinding.methods must contain only exact callables.")
        if len({id(method) for method in self.methods}) != len(self.methods):
            raise ValueError("PrivateMethodBinding.methods must not contain duplicates.")
        if not callable(self.bind):
            raise TypeError("PrivateMethodBinding.bind must be callable.")
        if not isinstance(self.allow_cross_scope, bool):
            raise TypeError("PrivateMethodBinding.allow_cross_scope must be a boolean.")


@dataclass(frozen=True)
class ModelAugmentation:
    name: str
    apply: Callable[[type[Any]], type[Any] | None]
    configuration_fingerprint: str | None = None
    provenance: str | None = None


@dataclass(frozen=True)
class PluginTable:
    """One table of a plugin, with the network scope that says how nodes share its rows.

    ``network=None`` follows the application mode.
    """

    table: Table
    network: DataScope | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.table, Table):
            raise TypeError("PluginTable.table must be a sqlalchemy Table.")
        if self.network is not None and self.network not in DATA_SCOPES:
            raise ValueError(f"PluginTable.network must be None or one of {sorted(DATA_SCOPES)}.")


@dataclass(frozen=True)
class ChangeHook:
    """A synchronous function that gets each committed or replicated row change."""

    run: Callable[[RowChange], None]
    tables: tuple[str, ...] | None = None  # None: every table

    def __post_init__(self) -> None:
        if not callable(self.run):
            raise TypeError("ChangeHook.run must be callable.")
        if self.tables is not None and (
            not isinstance(self.tables, tuple)
            or not self.tables
            or any(not isinstance(name, str) for name in self.tables)
        ):
            raise ValueError("ChangeHook.tables must be None or a non-empty tuple of strings.")

    def matches(self, table: str) -> bool:
        return self.tables is None or table in self.tables


@dataclass(frozen=True)
class NetworkTask:
    """A task that runs under the lease ``network.<name>``.

    ``run`` gets the lease and returns when ``lease.lost`` is set. ``scope`` is ``"local"``
    (one instance on each node) or ``"network"`` (one instance in the network); ``None`` follows
    ``Network(scope=...)`` of the application.
    """

    name: str
    run: Callable[[Lease], Awaitable[None]]
    permission: str | None = None
    scope: Literal["local", "network"] | None = None
    ttl_seconds: float = 30.0

    def __post_init__(self) -> None:
        validate_network_task_name(self.name)
        if not callable(self.run):
            raise TypeError("NetworkTask.run must be callable.")
        if self.permission is not None:
            try:
                validate_permission_name(self.permission, "NetworkTask.permission")
            except AccessError as error:
                raise ValueError(str(error)) from error
        if self.scope is not None:
            validate_network_task_scope(self.scope)
        validate_ttl(self.ttl_seconds)


@dataclass(frozen=True)
class ReadinessCheck:
    name: str
    run: Callable[[Any], bool | tuple[bool, str] | Awaitable[bool | tuple[bool, str]]]
    failure_code: str


@dataclass(frozen=True)
class CallContext:
    """One context value that a call takes to its worker."""

    name: str
    capture: Callable[[], Any]
    bind: Callable[[Any], Any]


@dataclass(frozen=True)
class MainProcessState:
    """One object that lives only in the main process.

    A worker replaces its own object with a proxy of the main one. The class
    names the methods that cross in ``__stackemic_worker_methods__``.
    """

    name: str
    get: Callable[[], Any]
    replace: Callable[[Any], None]


@dataclass(frozen=True)
class PluginContribution:
    call_context: tuple[CallContext, ...] = ()
    main_process_state: tuple[MainProcessState, ...] = ()
    model_augmentations: tuple[ModelAugmentation, ...] = ()
    tables: tuple[PluginTable, ...] = ()
    on_change: tuple[ChangeHook, ...] = ()
    network_tasks: tuple[NetworkTask, ...] = ()
    forwarded_headers: tuple[str, ...] = ()
    default_policies: tuple[tuple[str, PolicyDefaults], ...] = ()
    policy_plugins: tuple[PolicyPluginEntry, ...] = ()
    middlewares: tuple[MiddlewareSpec, ...] = ()
    exception_handlers: tuple[ExceptionHandlerMap, ...] = ()
    handler_wrappers: tuple[HandlerWrapper, ...] = ()
    readiness: tuple[ReadinessCheck, ...] = ()
    lifespan: tuple[Callable[..., Any], ...] = ()
    runtime_initializers: tuple[RuntimeInitializer, ...] = ()
    private_method_bindings: tuple[PrivateMethodBinding, ...] = ()
    client_surfaces: tuple[ClientSurfaceContribution, ...] = ()
    adapter_extensions: Mapping[str, tuple[Any, ...]] = field(default_factory=dict)
    requirements: tuple[Requirement, ...] = ()
    provided_capabilities: tuple[str, ...] = ()
    request_preflights: tuple[Any, ...] = ()
    runtime_build_required: bool = False
