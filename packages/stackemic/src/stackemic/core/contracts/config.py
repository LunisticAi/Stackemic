"""
ConfigGraph - Unified configuration schema for Stackemic.

Provides a complete, serializable representation of a Stack's configuration
including models, routes, and metadata.

RouteSpec is the authoritative source for all routing decisions.
"""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Tuple

from .applications import shared_route_hint
from .commit import COMMITTING_HTTP_METHODS, CommitPolicy
from .download import is_download_file_annotation
from .interfaces import InterfaceDeclaration, InterfaceSurfaceDeclaration

if TYPE_CHECKING:
    from ..models.watch_targets import Folder


@dataclass
class FieldSpec:
    """Specification for a model field."""

    name: str
    type: str
    required: bool = True
    default: Optional[Any] = None
    constraints: Dict[str, Any] = field(default_factory=dict)
    description: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        result = {
            "name": self.name,
            "type": self.type,
            "required": self.required,
        }
        if self.default is not None:
            result["default"] = self.default
        if self.constraints:
            result["constraints"] = self.constraints
        if self.description:
            result["description"] = self.description
        return result


@dataclass
class RouteOptions:
    """Options for route behavior."""

    stream: bool = False
    cache_ttl: Optional[int] = None
    is_async: bool = False
    response_status: Optional[int] = None
    strict_query: bool = True
    strict_body: bool = True
    max_body_bytes: Optional[int] = None
    query: Optional[Dict[str, Any]] = None
    policies: Dict[str, Any] = field(default_factory=dict)
    autostart: tuple[str, ...] = ()
    autostart_scope: str = "application"
    websocket_message_schema: Optional[Dict[str, Any]] = None

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "stream": self.stream,
            "strict_query": self.strict_query,
            "strict_body": self.strict_body,
        }
        if self.query is not None:
            result["query"] = self.query
        if self.websocket_message_schema is not None:
            result["websocket_message_schema"] = copy.deepcopy(self.websocket_message_schema)
        if self.cache_ttl is not None:
            result["cache_ttl"] = self.cache_ttl
        if self.is_async:
            result["is_async"] = self.is_async
        if self.response_status is not None:
            result["response_status"] = self.response_status
        if self.max_body_bytes is not None:
            result["max_body_bytes"] = int(self.max_body_bytes)
        if self.policies:
            result["policies"] = self.policies
        if self.autostart:
            result["autostart"] = list(self.autostart)
            result["autostart_scope"] = self.autostart_scope
        return result


@dataclass
class TypeInfo:
    """Type information for a route handler."""

    parameters: Dict[str, Any] = field(default_factory=dict)
    return_type: Any | None = None
    parameter_descriptions: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        result = {
            "parameters": {
                name: str(annotation) if annotation is not None else "Any"
                for name, annotation in self.parameters.items()
            },
            "return_type": str(self.return_type) if self.return_type is not None else "None",
        }
        if self.parameter_descriptions:
            result["parameter_descriptions"] = dict(self.parameter_descriptions)
        return result


@dataclass
class RouteSpec:
    """
    Specification for an HTTP route.

    This is the AUTHORITATIVE source for all routing decisions.
    The adapter routes from ConfigGraph.routes, not from model introspection.
    """

    # Identity
    id: str
    owner: str  # Model class name

    # Route definition
    path: str  # Full path including prefix: "/users/{id}"
    http_method: str  # GET, POST, PUT, PATCH, DELETE
    method_name: str  # Handler function name
    owner_model_id: str = ""

    # Handler reference (not serialized, set at runtime)
    handler: Optional[Callable] = field(default=None, repr=False)

    # Type information
    type_info: TypeInfo = field(default_factory=TypeInfo)

    # Options
    options: RouteOptions = field(default_factory=RouteOptions)

    # Documentation
    doc: Optional[Dict[str, Any]] = None
    interfaces: Dict[str, Tuple[InterfaceDeclaration, ...]] = field(default_factory=dict)
    stack_name: str | None = None
    stack_scope_id: str | None = None
    application_id: str | None = None
    name_prefix: str = ""  # What the root put before the class names of a merged application

    # Watcher handles (resolved from decorator watcher/watchers)
    watchers: Optional[Dict[str, str | Folder]] = None

    def __post_init__(self) -> None:
        if not self.owner_model_id:
            self.owner_model_id = self.owner
        # Generate ID if not provided
        if not self.id:
            self.id = self._generate_id()

    def _generate_id(self) -> str:
        """Generate stable route ID."""
        scope = self.stack_scope_id or self.stack_name or "global"
        return (
            f"{scope}:{self.owner_model_id}:{self.method_name}:"
            f"{self.http_method.upper()}:{self.path}"
        )

    def to_dict(self) -> Dict[str, Any]:
        result = {
            "id": self.id,
            "owner": self.owner,
            "owner_model_id": self.owner_model_id,
            "path": self.path,
            "http_method": self.http_method,
            "method_name": self.method_name,
            "type_info": self.type_info.to_dict(),
            "options": self.options.to_dict(),
        }
        if self.doc:
            result["doc"] = self.doc
        if self.interfaces:
            result["interfaces"] = {
                name: [declaration.to_dict() for declaration in declarations]
                for name, declarations in sorted(self.interfaces.items())
            }
        if self.stack_name:
            result["stack_name"] = self.stack_name
        if self.stack_scope_id:
            result["stack_scope_id"] = self.stack_scope_id
        if self.application_id:
            result["application_id"] = self.application_id
        if self.watchers:
            result["watchers"] = {
                name: target if isinstance(target, str) else target.to_dict()
                for name, target in self.watchers.items()
            }
        return result

    @property
    def sort_key(self) -> Tuple[str, str, str, str, str]:
        """Key for deterministic ordering by scoped owner and transport."""
        return (
            self.stack_scope_id or self.stack_name or "global",
            self.owner_model_id,
            self.path,
            self.http_method,
            self.method_name,
        )

    @property
    def owner_class(self) -> str:
        """The name of the owner class in the code, without the prefix of ``owner``."""
        return self.owner.removeprefix(self.name_prefix)

    @property
    def owner_qualified_name(self) -> str:
        """``module.qualname`` of the owner class, or nothing for a route without a class."""
        return self.owner_model_id.rpartition(":")[2] if ":" in self.owner_model_id else ""

    @property
    def stack_class(self) -> str | None:
        """The name of the Stack class in the code, without the prefix of ``stack_name``."""
        return self.stack_name and self.stack_name.removeprefix(self.name_prefix)

    # Convenience accessors for common options
    @property
    def stream(self) -> bool:
        return self.options.stream

    @property
    def declares_response_body(self) -> bool:
        """Whether the handler annotates a return value other than ``None``."""
        declared = self.type_info.return_type
        return declared is not None and declared not in (inspect.Signature.empty, type(None))

    @property
    def returns_file(self) -> bool:
        """Whether the handler declares ``-> DownloadFile`` and sends a binary body."""
        return is_download_file_annotation(self.type_info.return_type)

    @property
    def autostart(self) -> tuple[str, ...]:
        return self.options.autostart

    @property
    def autostart_scope(self) -> str:
        return self.options.autostart_scope

    @property
    def policies(self) -> Dict[str, Any]:
        return self.options.policies

    @property
    def permissions(self) -> List[str]:
        auth = self.options.policies.get("auth", {})
        value = auth.get("permissions", [])
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            return value
        return []

    @property
    def validation(self) -> bool:
        validation = self.options.policies.get("validation", {})
        if not isinstance(validation, dict):
            return True
        return bool(validation.get("enabled", True))

    @property
    def rate_limit(self) -> Optional[str]:
        rate_limit = self.options.policies.get("rate_limit", {})
        if not isinstance(rate_limit, dict):
            return None
        limit = rate_limit.get("limit")
        if limit is None:
            return None
        return str(limit)

    @property
    def response_status(self) -> Optional[int]:
        return self.options.response_status

    @property
    def commit_policy(self) -> CommitPolicy:
        if self.stream:
            return CommitPolicy.EXPLICIT_ONLY
        if self.http_method.upper() not in COMMITTING_HTTP_METHODS:
            return CommitPolicy.EXPLICIT_ONLY
        if self.idempotency_enabled:
            return CommitPolicy.RUNTIME_ONLY
        return CommitPolicy.COMMIT_ON_SUCCESS

    @property
    def idempotency_enabled(self) -> bool:
        """Whether each call of this endpoint needs an idempotency key."""

        idempotency = self.policies.get("idempotency")
        return isinstance(idempotency, dict) and bool(idempotency.get("enabled"))


@dataclass(frozen=True)
class NetworkScopeSpec:
    """A resolved network scope and the rule that produced it."""

    value: str
    source: str

    def to_dict(self) -> Dict[str, str]:
        return {"value": self.value, "source": self.source}


@dataclass
class ModelSpec:
    """Specification for a model.

    Note: enums supports multiple formats:
    - Simple list: {"status": ["pending", "active"]}
    - Labeled dict: {"status": {"pending": {"label": "Pending"}}}
    """

    name: str
    tablename: str
    qualified_name: str = ""
    stack_scope_id: str | None = None
    route_base: str = ""  # Base path for routes, e.g., "users"
    fields: List[FieldSpec] = field(default_factory=list)
    enums: Dict[str, Any] = field(default_factory=dict)  # List[str] or labeled dict
    indexes: List[str] = field(default_factory=list)
    vector: Dict[str, Any] = field(default_factory=dict)
    hotswap: bool = False  # True for factory-generated hotswap tables
    declared_network: str | None = None  # the ``__network__`` class attribute
    network: NetworkScopeSpec | None = None  # the resolved scope, set at boot
    application_id: str | None = None  # the merged application that owns it, set at boot

    def __post_init__(self) -> None:
        if not self.qualified_name:
            self.qualified_name = self.name
        if not self.route_base:
            self.route_base = self.tablename or self.name.lower()

    @property
    def id(self) -> str:
        return f"{self.stack_scope_id or 'global'}:{self.qualified_name}"

    @property
    def class_name(self) -> str:
        """The name of the class in the code; ``name`` can carry an application prefix."""
        return self.qualified_name.rpartition(".")[2]

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "name": self.name,
            "qualified_name": self.qualified_name,
            "tablename": self.tablename,
            "route_base": self.route_base,
            "fields": [f.to_dict() for f in self.fields],
            "enums": self.enums,
            "indexes": self.indexes,
        }
        if self.stack_scope_id:
            result["stack_scope_id"] = self.stack_scope_id
        if self.hotswap:
            result["hotswap"] = True
        if self.vector:
            result["vector"] = self.vector
        if self.network is not None:
            result["network"] = self.network.to_dict()
        return result


@dataclass
class JobSpec:
    """Specification for one durable job operation."""

    id: str
    owner: str
    method_name: str
    stack_name: str
    path: str
    stack_scope_id: str | None = None
    schedule: str | None = None  # the schedule key, for example "every:60.0"
    declared_queue: str | None = None  # @job(queue=...)
    queue: NetworkScopeSpec | None = None

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "id": self.id,
            "owner": self.owner,
            "method_name": self.method_name,
            "stack_name": self.stack_name,
            "path": self.path,
        }
        if self.stack_scope_id is not None:
            result["stack_scope_id"] = self.stack_scope_id
        if self.schedule is not None:
            result["schedule"] = self.schedule
        if self.declared_queue is not None:
            result["declared_queue"] = self.declared_queue
        if self.queue is not None:
            result["queue"] = self.queue.to_dict()
        return result


@dataclass
class NetworkTaskSpec:
    """Specification for one lease-backed network task operation."""

    id: str
    owner: str
    method_name: str
    stack_name: str
    path: str
    name: str  # the network task name; the lease is ``network.<name>``
    stack_scope_id: str | None = None
    permission: str | None = None
    ttl_seconds: float = 30.0
    declared_scope: str | None = None  # @network(scope=...)
    scope: NetworkScopeSpec | None = None

    def to_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "id": self.id,
            "owner": self.owner,
            "method_name": self.method_name,
            "stack_name": self.stack_name,
            "path": self.path,
            "name": self.name,
            "ttl_seconds": self.ttl_seconds,
        }
        if self.stack_scope_id is not None:
            result["stack_scope_id"] = self.stack_scope_id
        if self.permission is not None:
            result["permission"] = self.permission
        if self.declared_scope is not None:
            result["declared_scope"] = self.declared_scope
        if self.scope is not None:
            result["scope"] = self.scope.to_dict()
        return result


@dataclass(frozen=True)
class FileScopeSpec:
    """The network scope of one file location or one folder of it."""

    location: str
    folder: str  # "" is the whole location
    network: NetworkScopeSpec

    def matches(self, location: str, path: str) -> bool:
        if location != self.location:
            return False
        return self.folder == "" or path == self.folder or path.startswith(self.folder + "/")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "location": self.location,
            "folder": self.folder,
            "network": self.network.to_dict(),
        }


@dataclass(frozen=True)
class PluginTableScopeSpec:
    """The network scope of one plugin table."""

    table: str
    network: NetworkScopeSpec

    def to_dict(self) -> Dict[str, Any]:
        return {"table": self.table, "network": self.network.to_dict()}


@dataclass
class NetworkSpec:
    """The resolved network scopes of the items that are not models or jobs."""

    mode: str
    files: Tuple[FileScopeSpec, ...] = ()
    plugin_tables: Tuple[PluginTableScopeSpec, ...] = ()

    def file_scope(self, location: str, path: str) -> str:
        """The scope of one file: the entry with the longest matching folder, else local."""
        best: FileScopeSpec | None = None
        for entry in self.files:
            if entry.matches(location, path) and (
                best is None or len(entry.folder) > len(best.folder)
            ):
                best = entry
        return best.network.value if best is not None else "local"

    def shared_locations(self) -> Tuple[str, ...]:
        """The locations with at least one entry that is not local, sorted."""
        return tuple(
            sorted({entry.location for entry in self.files if entry.network.value != "local"})
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "mode": self.mode,
            "files": [entry.to_dict() for entry in self.files],
            "plugin_tables": [entry.to_dict() for entry in self.plugin_tables],
        }


@dataclass
class StackSpec:
    """Specification for a Stack composition."""

    name: str
    primary: str
    ingestions: List[str] = field(default_factory=list)
    models: List[str] = field(default_factory=list)
    constellations: List[str] = field(default_factory=list)
    plugins: List[str] = field(default_factory=list)
    surfaces: List[str] = field(default_factory=list)
    policy_defaults: Dict[str, Any] = field(default_factory=dict)
    stack_scope_id: str | None = None
    doc: Dict[str, str] = field(default_factory=lambda: {"summary": "", "description": ""})

    @property
    def id(self) -> str:
        return f"{self.stack_scope_id or 'global'}:{self.name}"

    def to_dict(self) -> Dict[str, Any]:
        result = {
            "name": self.name,
            "primary": self.primary,
            "ingestions": self.ingestions,
            "models": self.models,
            "constellations": self.constellations,
            "plugins": self.plugins,
            "surfaces": self.surfaces,
            "policy_defaults": self.policy_defaults,
            "doc": dict(self.doc),
        }
        if self.stack_scope_id:
            result["stack_scope_id"] = self.stack_scope_id
        return result


@dataclass
class ConfigGraph:
    """
    Complete configuration graph for a Stack.

    Contains all models, routes, and metadata in a serializable format.
    The hash is stable across runs when the same configuration is used.

    IMPORTANT: ConfigGraph.routes is the AUTHORITATIVE source for routing.
    Adapters must route from here, not from model introspection.
    """

    config_version: int = 2
    generated_at: str = ""
    hash: str = ""
    models: Dict[str, ModelSpec] = field(default_factory=dict)
    routes: List[RouteSpec] = field(default_factory=list)
    stacks: Dict[str, StackSpec] = field(default_factory=dict)
    interface_surfaces: Tuple[InterfaceSurfaceDeclaration, ...] = ()
    jobs: Dict[str, JobSpec] = field(default_factory=dict)
    network_tasks: Dict[str, NetworkTaskSpec] = field(default_factory=dict)
    network: NetworkSpec | None = None
    defer_hash: bool = False

    # Runtime: handler lookup by route ID
    _handlers: Dict[str, Callable] = field(default_factory=dict, repr=False)
    _job_handlers: Dict[str, Callable] = field(default_factory=dict, repr=False)
    _network_task_handlers: Dict[str, Callable] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        if not self.generated_at:
            self.generated_at = datetime.now(timezone.utc).isoformat()
        if not self.hash and not self.defer_hash:
            self.hash = self._compute_hash()

    def refresh_hash(self) -> str:
        """Refresh and return the stable configuration hash."""
        self.hash = self._compute_hash()
        return self.hash

    def clone(self) -> ConfigGraph:
        """Return a fully independent graph for one consumer or application."""
        return copy.deepcopy(self)

    def replacing(
        self,
        *,
        removed_route_ids: frozenset[str],
        removed_model_ids: frozenset[str],
        removed_stack_ids: frozenset[str],
        addition: ConfigGraph,
    ) -> ConfigGraph:
        """Return a new graph with the removed records dropped and ``addition`` merged in."""
        graph = ConfigGraph(defer_hash=True)
        for model_id, model_spec in self.models.items():
            if model_id not in removed_model_ids:
                graph.add_model(model_spec)
        for route in self.routes:
            if route.id not in removed_route_ids:
                graph.add_route(route)
        for stack_id, stack_spec in self.stacks.items():
            if stack_id not in removed_stack_ids:
                graph.add_stack(stack_spec)
        for job in self.jobs.values():
            graph.add_job(job, self._job_handlers[job.id])
        for task in self.network_tasks.values():
            graph.add_network_task(task, self._network_task_handlers[task.id])
        for model_spec in addition.models.values():
            graph.add_model(model_spec)
        for route in addition.routes:
            graph.add_route(route)
        for stack_spec in addition.stacks.values():
            graph.add_stack(stack_spec)
        graph.set_interface_surfaces(self.interface_surfaces)
        if self.network is not None:
            graph.set_network(self.network)
        graph.refresh_hash()
        return graph

    def _mark_changed(self) -> None:
        if self.defer_hash:
            self.hash = ""
            return
        self.refresh_hash()

    def _compute_hash(self) -> str:
        """Compute stable hash of the configuration."""
        # Sort routes for determinism
        sorted_routes = sorted(self.routes, key=lambda r: r.sort_key)
        sorted_interfaces = sorted(
            self.interface_surfaces,
            key=lambda surface: json.dumps(
                surface.to_dict(), sort_keys=True, separators=(",", ":")
            ),
        )

        data = {
            "config_version": self.config_version,
            "models": {k: v.to_dict() for k, v in sorted(self.models.items())},
            "routes": [r.to_dict() for r in sorted_routes],
            "stacks": {k: v.to_dict() for k, v in sorted(self.stacks.items())},
            "interfaces": [surface.to_dict() for surface in sorted_interfaces],
        }
        data.update(self._network_sections())

        canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()[:16]

    def to_dict(self) -> Dict[str, Any]:
        """Convert to JSON-serializable dict."""
        if not self.hash:
            self.refresh_hash()
        sorted_interfaces = sorted(
            self.interface_surfaces,
            key=lambda surface: json.dumps(
                surface.to_dict(), sort_keys=True, separators=(",", ":")
            ),
        )
        result: Dict[str, Any] = {
            "config_version": self.config_version,
            "generated_at": self.generated_at,
            "hash": self.hash,
            "models": {k: v.to_dict() for k, v in self.models.items()},
            "routes": [r.to_dict() for r in sorted(self.routes, key=lambda r: r.sort_key)],
            "stacks": {k: v.to_dict() for k, v in self.stacks.items()},
            "interfaces": [surface.to_dict() for surface in sorted_interfaces],
        }
        result.update(self._network_sections())
        return result

    def _network_sections(self) -> Dict[str, Any]:
        """The job, network task, and network sections; absent when the graph has none."""
        sections: Dict[str, Any] = {}
        if self.jobs:
            sections["jobs"] = [job.to_dict() for job in self.iter_jobs()]
        if self.network_tasks:
            sections["network_tasks"] = [item.to_dict() for item in self.iter_network_tasks()]
        if self.network is not None:
            sections["network"] = self.network.to_dict()
        return sections

    def add_model(self, spec: ModelSpec) -> None:
        """Add a model spec and recompute hash."""
        if spec.id in self.models:
            raise ValueError(f"Duplicate model identity: {spec.id}")
        self.models[spec.id] = spec
        self._mark_changed()

    def add_route(self, spec: RouteSpec) -> None:
        """Add a route spec and recompute hash."""
        if any(route.id == spec.id for route in self.routes):
            raise ValueError(f"Duplicate route identity: {spec.id}")
        transport = (spec.http_method.upper(), spec.path)
        for route in self.routes:
            if (route.http_method.upper(), route.path) == transport:
                raise ValueError(
                    f"Duplicate route transport: {transport[0]} {transport[1]}"
                    f"{shared_route_hint(route.application_id, spec.application_id)}"
                )
        self.routes.append(spec)
        # Register handler if present
        if spec.handler is not None:
            self._handlers[spec.id] = spec.handler
        self._mark_changed()

    def add_stack(self, spec: StackSpec) -> None:
        """Add a stack spec and recompute hash."""
        if spec.id in self.stacks:
            raise ValueError(f"Duplicate stack identity: {spec.id}")
        self.stacks[spec.id] = spec
        self._mark_changed()

    def add_job(self, spec: JobSpec, handler: Callable) -> None:
        """Add a durable job spec and recompute hash."""
        if spec.id in self.jobs:
            if self._job_handlers.get(spec.id) is handler:
                return
            raise ValueError(f"Duplicate durable job operation identity: {spec.id}")
        self.jobs[spec.id] = spec
        self._job_handlers[spec.id] = handler
        self._mark_changed()

    def get_job_handler(self, job_id: str) -> Optional[Callable]:
        """Get the handler of a durable job."""
        return self._job_handlers.get(job_id)

    def iter_jobs(self) -> List[JobSpec]:
        """Iterate durable jobs sorted by id."""
        return sorted(self.jobs.values(), key=lambda job: job.id)

    def add_network_task(self, spec: NetworkTaskSpec, handler: Callable) -> None:
        """Add a network task spec and recompute hash."""
        if spec.id in self.network_tasks:
            if self._network_task_handlers.get(spec.id) is handler:
                return
            raise ValueError(f"Duplicate network task operation identity: {spec.id}")
        if any(existing.name == spec.name for existing in self.network_tasks.values()):
            raise ValueError(f"Duplicate network task name: {spec.name}")
        self.network_tasks[spec.id] = spec
        self._network_task_handlers[spec.id] = handler
        self._mark_changed()

    def get_network_task_handler(self, network_task_id: str) -> Optional[Callable]:
        """Get the handler of a network task."""
        return self._network_task_handlers.get(network_task_id)

    def iter_network_tasks(self) -> List[NetworkTaskSpec]:
        """Iterate network tasks sorted by id."""
        return sorted(self.network_tasks.values(), key=lambda item: item.id)

    def set_network(self, spec: NetworkSpec | None) -> None:
        self.network = spec
        self._mark_changed()

    def set_interface_surfaces(self, declarations: Tuple[InterfaceSurfaceDeclaration, ...]) -> None:
        self.interface_surfaces = declarations
        self._mark_changed()

    def get_handler(self, route_id: str) -> Optional[Callable]:
        """Get handler for a route ID."""
        return self._handlers.get(route_id)

    def get_route_by_id(self, route_id: str) -> Optional[RouteSpec]:
        """Get route by ID."""
        for route in self.routes:
            if route.id == route_id:
                return route
        return None

    def get_routes_for_owner(self, owner: str) -> List[RouteSpec]:
        """Get all routes for a model owner."""
        return [r for r in self.routes if r.owner == owner]

    def iter_routes(self) -> List[RouteSpec]:
        """Iterate routes in canonical order."""
        return sorted(self.routes, key=lambda r: r.sort_key)

    def required_interfaces(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    interface
                    for route in self.routes
                    for interface, declarations in route.interfaces.items()
                    if declarations
                }
                | {surface.interface for surface in self.interface_surfaces}
            )
        )
