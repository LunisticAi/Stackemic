from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Callable, Literal, Mapping, cast

from stackemic.access import Access, AccessError, validate_permission_name
from stackemic.core.identity.tenancy import normalize_tenant
from stackemic.core.models.decorators import endpoint_original

from .admission import JobAdmission, is_job_admission, validate_labels
from .errors import NetworkConfigError
from .resources import NodeCapacity, NodeResources
from .scope import NetworkMode, validate_data_scope, validate_mode, validate_network_task_scope
from .transport import MAX_LIGHT_STREAM_BUDGET, is_peer_transport_provider

if TYPE_CHECKING:
    from .certificates import Certificate
    from .routing import RoutingStrategy  # ``routing`` imports this module

ReplicationPolicy = Literal["owner", "multi_writer"]

POLICIES: frozenset[str] = frozenset({"owner", "multi_writer"})
QUEUE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,62}$")
NODE_QUEUE_PATTERN = re.compile(r"^node:[0-9a-f]{64}$")
# A lease name; a key of ``Network.lease_permissions`` is a prefix that follows the same rule.
LEASE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
# The range of ``Network.max_message_bytes``; a pull request names its limit in the same range.
MIN_MESSAGE_BYTES = 65_536
MAX_MESSAGE_BYTES = 67_108_864
# The largest value of ``Network.max_blob_bytes`` (1 TiB).
MAX_BLOB_BYTES = 1_099_511_627_776


def endpoint_label(endpoint: Any) -> str:
    """A readable name for an endpoint callable in messages."""

    return str(getattr(endpoint, "__qualname__", None) or repr(endpoint))


def validate_queue_name(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not QUEUE_PATTERN.fullmatch(value)
        or value.startswith("node:")
        or value == "local"
    ):
        raise NetworkConfigError(f"network queue name is invalid: {value!r}")
    return value


def is_route_name(value: Any) -> bool:
    """True for a plain queue name or a node-pinned ``node:<64 hex>`` queue."""

    if not isinstance(value, str):
        return False
    if value.startswith("node:"):
        return NODE_QUEUE_PATTERN.fullmatch(value) is not None
    return value != "local" and QUEUE_PATTERN.fullmatch(value) is not None


def validate_job_queue(value: Any) -> str:
    """``"local"``, a queue name, or ``"node:<id>"``: the queue of a durable job."""

    if value == "local" or is_route_name(value):
        return cast(str, value)
    raise NetworkConfigError(f"job queue is invalid: {value!r}")


def _permissions(value: Any, label: str) -> tuple[str, ...]:
    """Sorted, distinct permission names, checked for their grammar only."""

    if not isinstance(value, (tuple, list, frozenset, set)) or not value:
        raise NetworkConfigError(f"{label} must be a non-empty tuple of names")
    items = tuple(value)
    try:
        for name in items:
            validate_permission_name(name, label)
    except AccessError as error:
        raise NetworkConfigError(str(error)) from error
    if len(set(items)) != len(items):
        raise NetworkConfigError(f"{label} must not contain duplicates")
    return tuple(sorted(items))


LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _split_target(target: Any) -> tuple[str, int]:
    if not isinstance(target, str):
        raise NetworkConfigError("service target must be a 'host:port' string")
    host, separator, port_text = target.rpartition(":")
    host = host[1:-1] if host.startswith("[") and host.endswith("]") else host
    if not separator or host not in LOOPBACK_HOSTS or not port_text.isdigit():
        raise NetworkConfigError(
            f"service target must be 127.0.0.1:<port>, localhost:<port>, or [::1]:<port>: {target!r}"
        )
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise NetworkConfigError(f"service target port must be in 1..65535: {target!r}")
    return host, port


@dataclass(frozen=True)
class Service:
    """A local loopback TCP service that other nodes may reach through a forward."""

    target: str
    permissions: tuple[str, ...]
    tenants: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _split_target(self.target)
        object.__setattr__(
            self, "permissions", _permissions(self.permissions, "service.permissions")
        )
        tenants = tuple(self.tenants)
        for tenant in tenants:
            try:
                valid = isinstance(tenant, str) and normalize_tenant(tenant) == tenant
            except ValueError:
                valid = False
            if not valid:
                raise NetworkConfigError(f"service.tenants contains an invalid tenant: {tenant!r}")
        object.__setattr__(self, "tenants", tenants)

    @property
    def host(self) -> str:
        return _split_target(self.target)[0]

    @property
    def port(self) -> int:
        return _split_target(self.target)[1]


@dataclass(frozen=True)
class NetworkContribution:
    """Network declarations an application adds to the ``Network`` of the root that runs it.

    The contribution is data: it starts no runtime, and it is validated by the
    ``Network`` that receives it. The root keeps the transport, roles, key directory,
    and tuning values.
    """

    queues: tuple[str, ...] = ()
    scopes: Mapping[Any, str] = field(default_factory=dict)
    live: tuple[type, ...] = ()
    #: Models whose rows only the network admin writes.
    admin_written: tuple[type, ...] = ()
    expose: tuple[Callable[..., Any], ...] = ()
    lease_permissions: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    advertised_keys: tuple[str, ...] = ()
    services: Mapping[str, Service] = field(default_factory=dict)
    labels: tuple[str, ...] = ()
    admission: JobAdmission | None = None
    #: Name to function: the node advertises the current value of each function under its name.
    advertise: Mapping[str, Callable[[], Any]] = field(default_factory=dict)
    #: Scores the nodes for the jobs of this application.
    routing: RoutingStrategy | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "queues", tuple(self.queues))
        _join_advertise(self)
        object.__setattr__(self, "live", tuple(self.live))
        object.__setattr__(self, "admin_written", tuple(self.admin_written))
        object.__setattr__(self, "labels", tuple(self.labels))
        object.__setattr__(self, "expose", tuple(self.expose))
        checked = {
            key: _permissions(value, f"network.lease_permissions[{key!r}]")
            for key, value in dict(self.lease_permissions).items()
        }
        object.__setattr__(self, "lease_permissions", MappingProxyType(checked))
        for name in ("scopes", "services"):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))
        _check_admission(self.admission)
        _check_routing(self.routing)

    @property
    def is_empty(self) -> bool:
        return not any(getattr(self, name) for name in _CONTRIBUTED_FIELDS)

    @classmethod
    def of(cls, network: Network) -> NetworkContribution:
        return cls(**{name: getattr(network, name) for name in _CONTRIBUTED_FIELDS})

    def merged_with(self, other: NetworkContribution, *, owner: str) -> NetworkContribution:
        """Add ``other``, which ``owner`` declared; a different value for one key is an error."""

        def conflict(name: str, key: Any = None) -> NetworkConfigError:
            where = f"network.{name}" if key is None else f"network.{name}[{key!r}]"
            return NetworkConfigError(
                f"Application '{owner}' contributes {where}, which has a different value "
                "in this network."
            )

        # Each read of ``Runner.status`` gives a new function, so an endpoint is compared by the
        # method it wraps.
        exposed = {endpoint_original(item): item for item in self.expose}
        for item in other.expose:
            exposed.setdefault(endpoint_original(item), item)
        values: dict[str, Any] = {
            "expose": tuple(exposed.values()),
            "queues": tuple(dict.fromkeys((*self.queues, *other.queues))),
            "live": tuple(dict.fromkeys((*self.live, *other.live))),
            "admin_written": tuple(dict.fromkeys((*self.admin_written, *other.admin_written))),
            "labels": tuple(dict.fromkeys((*self.labels, *other.labels))),
            # A name that both declare fails below, as an advertised key.
            "advertise": {**self.advertise, **other.advertise},
        }
        for name in ("scopes", "lease_permissions", "services"):
            merged = dict(getattr(self, name))
            # Each read of ``Runner.status`` gives a new function, so an endpoint is
            # compared by the method it wraps.
            known = {endpoint_original(key): key for key in merged}
            for key, value in getattr(other, name).items():
                existing = known.get(endpoint_original(key), key)
                if existing in merged and merged[existing] != value:
                    raise conflict(name, key)
                merged[existing] = value
            values[name] = merged
        keys = list(self.advertised_keys)
        for key in other.advertised_keys:
            if key in keys:
                raise conflict("advertised_keys", key)
            keys.append(key)
        values["advertised_keys"] = tuple(keys)
        # Each application keeps its own policy; this value only tells that one is contributed.
        values["admission"] = other.admission if self.admission is None else self.admission
        values["routing"] = other.routing if self.routing is None else self.routing
        return NetworkContribution(**values)


_CONTRIBUTED_FIELDS = tuple(NetworkContribution.__dataclass_fields__)
# The declarations that the root network takes over; a job policy stays with its application.
_NETWORK_FIELDS = tuple(
    name for name in _CONTRIBUTED_FIELDS if name not in ("admission", "routing")
)


def _join_advertise(declaration: Network | NetworkContribution) -> None:
    """Check ``advertise`` and add its names to ``advertised_keys``."""

    advertise = dict(declaration.advertise)
    if not all(callable(function) for function in advertise.values()):
        raise NetworkConfigError("network.advertise must map names to functions")
    keys = tuple(declaration.advertised_keys)
    keys += tuple(name for name in advertise if name not in keys)
    object.__setattr__(declaration, "advertise", MappingProxyType(advertise))
    object.__setattr__(declaration, "advertised_keys", keys)


def _check_routing(routing: Any) -> None:
    if routing is not None and not callable(routing):
        raise NetworkConfigError("network.routing must be a function of (offer, node)")


def _check_admission(admission: Any) -> None:
    if admission is not None and not is_job_admission(admission):
        raise NetworkConfigError(
            "network.admission must provide admit(offer) and release(offer, outcome)"
        )


@dataclass(frozen=True)
class Network:
    """Peer-to-peer node network settings for one Stackemic application."""

    transport: Any
    #: The role and permission names granted to this node.
    roles: tuple[str, ...]
    queues: tuple[str, ...] = ()
    #: The permissions of the origins whose jobs this runner runs.
    job_permissions: tuple[str, ...] = ()
    #: The permissions that read and write replicated data. A node without one of them
    #: handles only the coordination tables.
    data_permissions: tuple[str, ...] = ("admin",)
    #: The permissions of the nodes that may claim the jobs of this node.
    claim_permissions: tuple[str, ...] = ()
    scope: NetworkMode = "local"
    scopes: Mapping[Any, str] = field(default_factory=dict)
    live: tuple[type, ...] = ()
    #: Models whose rows only the network admin writes; each needs a replicated scope.
    admin_written: tuple[type, ...] = ()
    expose: tuple[Callable[..., Any], ...] = ()
    lease_permissions: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    advertised_keys: tuple[str, ...] = ()
    services: Mapping[str, Service] = field(default_factory=dict)
    labels: tuple[str, ...] = ()
    admission: JobAdmission | None = None
    #: The part of this machine that jobs and reservations may use; ``None`` measures and publishes
    #: nothing.
    capacity: NodeCapacity | None = None
    #: Name to function: the node advertises the current value of each function under its name.
    advertise: Mapping[str, Callable[[], Any]] = field(default_factory=dict)
    #: Scores the nodes for a job; with ``capacity`` the default is ``most_room``.
    routing: RoutingStrategy | None = None
    key_dir: str | os.PathLike[str] | None = None
    blob_dir: str | os.PathLike[str] | None = None
    heartbeat_interval_seconds: float = 2.0
    suspect_after_missed_heartbeats: int = 3
    dead_after_seconds: float = 30.0
    view_size: int = 8
    idle_session_seconds: float = 60.0
    claim_lease_seconds: float = 60.0
    sync_interval_seconds: float = 10.0
    sync_batch_size: int = 500
    max_message_bytes: int = 4 * 1024 * 1024
    max_blob_bytes: int = 1_073_741_824
    blob_store_max_bytes: int | None = None
    blob_gc_interval_seconds: float = 600.0
    blob_fetch_peers: int = 4
    max_clock_drift_seconds: float = 300.0
    change_retention_seconds: float = 7 * 24 * 3600.0
    invite_ttl_seconds: float = 900.0
    certificate_ttl_seconds: float = 30 * 24 * 3600.0
    renew_before_seconds: float = 7 * 24 * 3600.0
    role_certificate_ttl_seconds: Mapping[str, float] = field(default_factory=dict)
    rpc_timeout_seconds: float = 30.0
    lease_grace_seconds: float = 2.0
    stream_idle_timeout_seconds: float | None = None
    light_stream_budget: int = 64

    def with_contribution(self, contribution: NetworkContribution, *, owner: str) -> Network:
        """Return this network with the declarations that ``owner`` contributes."""

        if contribution.is_empty:
            return self
        merged = NetworkContribution.of(self).merged_with(contribution, owner=owner)
        return replace(self, **{name: getattr(merged, name) for name in _NETWORK_FIELDS})

    def __post_init__(self) -> None:
        if not is_peer_transport_provider(self.transport):
            raise NetworkConfigError(
                "network.transport must provide a name and an async bind(secret_key=, alpns=)"
            )
        object.__setattr__(self, "roles", _permissions(self.roles, "network.roles"))
        claim_permissions = tuple(self.claim_permissions)
        if claim_permissions:
            claim_permissions = _permissions(claim_permissions, "network.claim_permissions")
        object.__setattr__(self, "claim_permissions", claim_permissions)
        queues = tuple(self.queues)
        for queue in queues:
            validate_queue_name(queue)
        if queues and not claim_permissions:
            raise NetworkConfigError(
                "network.queues needs claim_permissions: the permissions of the nodes that may "
                "claim jobs"
            )
        object.__setattr__(self, "queues", queues)
        job_permissions = tuple(self.job_permissions)
        if job_permissions:
            job_permissions = _permissions(job_permissions, "network.job_permissions")
        if queues and not job_permissions:
            raise NetworkConfigError(
                "network.queues needs job_permissions: the permissions of the nodes whose jobs "
                "this runner runs"
            )
        object.__setattr__(self, "job_permissions", job_permissions)
        object.__setattr__(
            self,
            "data_permissions",
            _permissions(self.data_permissions, "network.data_permissions"),
        )

        expose = tuple(self.expose)
        for endpoint in expose:
            if isinstance(endpoint, str) or not callable(endpoint):
                raise NetworkConfigError(
                    "network.expose must list endpoint methods such as Runner.status"
                )
        object.__setattr__(self, "expose", expose)

        lease_permissions: dict[str, tuple[str, ...]] = {}
        for prefix, names in dict(self.lease_permissions).items():
            if not isinstance(prefix, str) or LEASE_NAME.fullmatch(prefix) is None:
                raise NetworkConfigError(
                    f"network.lease_permissions keys must be lease name prefixes, got {prefix!r}"
                )
            lease_permissions[prefix] = _permissions(
                names, f"network.lease_permissions[{prefix!r}]"
            )
        object.__setattr__(self, "lease_permissions", MappingProxyType(lease_permissions))

        validate_mode(self.scope)
        scopes: dict[Any, str] = {}
        for item, value in dict(self.scopes).items():
            if isinstance(item, type):
                # The boot matches a model by its qualified name, so a table name that is a
                # template (``"{main}_chunks"``) is accepted.
                name = getattr(item, "__tablename__", None)
                if not isinstance(name, str) or not name or name.startswith("_stackemic_"):
                    raise NetworkConfigError(
                        f"network.scopes keys must be model classes with a table or @job "
                        f"operations, got {item!r}"
                    )
                scopes[item] = validate_data_scope(
                    value,
                    what=f"network.scopes[{item.__qualname__}]",
                    allow_owner=not callable(getattr(item, "get_vector_spec", None)),
                )
            elif callable(item):
                if getattr(item, "_stackemic_network_metadata", None) is not None:
                    scopes[item] = validate_network_task_scope(value)
                else:
                    scopes[item] = validate_job_queue(value)
            else:
                raise NetworkConfigError(
                    f"network.scopes keys must be model classes or @job operations, got {item!r}"
                )
        object.__setattr__(self, "scopes", MappingProxyType(scopes))

        live: list[type] = []
        for item in self.live:
            name = getattr(item, "__tablename__", None)
            if (
                not isinstance(item, type)
                or not isinstance(name, str)
                or not name
                or name.startswith("_stackemic_")
                or callable(getattr(item, "get_vector_spec", None))
            ):
                raise NetworkConfigError(
                    f"network.live entries must be model classes with a table, got {item!r}"
                )
            live.append(item)
        object.__setattr__(self, "live", tuple(dict.fromkeys(live)))

        if any(not isinstance(item, type) for item in self.admin_written):
            raise NetworkConfigError("network.admin_written must list model classes")
        object.__setattr__(self, "admin_written", tuple(dict.fromkeys(self.admin_written)))

        if self.capacity is not None and not isinstance(self.capacity, NodeCapacity):
            raise NetworkConfigError("network.capacity must be a NodeCapacity")
        _join_advertise(self)
        keys = self.advertised_keys
        if len(set(keys)) != len(keys) or any(
            not isinstance(key, str) or not key or len(key) > 64 for key in keys
        ):
            raise NetworkConfigError(
                "network.advertised_keys must be a tuple of distinct non-empty names of at most 64 characters"
            )

        services: dict[str, Service] = {}
        for name, service in dict(self.services).items():
            validate_queue_name(name)
            if not isinstance(service, Service):
                raise NetworkConfigError(f"network.services[{name!r}] must be a Service")
            services[name] = service
        object.__setattr__(self, "services", MappingProxyType(services))

        object.__setattr__(self, "labels", validate_labels(self.labels, "network.labels"))
        _check_admission(self.admission)
        _check_routing(self.routing)
        if self.admission is not None and not self.queues:
            raise NetworkConfigError("network.admission requires network.queues")

        for name in (
            "heartbeat_interval_seconds",
            "dead_after_seconds",
            "claim_lease_seconds",
            "sync_interval_seconds",
            "max_clock_drift_seconds",
            "change_retention_seconds",
            "invite_ttl_seconds",
            "certificate_ttl_seconds",
            "renew_before_seconds",
            "rpc_timeout_seconds",
            "lease_grace_seconds",
            "idle_session_seconds",
            "blob_gc_interval_seconds",
        ):
            if not getattr(self, name) > 0:
                raise NetworkConfigError(f"network.{name} must be > 0")
        if (
            self.stream_idle_timeout_seconds is not None
            and not self.stream_idle_timeout_seconds > 0
        ):
            raise NetworkConfigError("network.stream_idle_timeout_seconds must be > 0 or None")
        if (
            isinstance(self.view_size, bool)
            or not isinstance(self.view_size, int)
            or not 2 <= self.view_size <= 32
        ):
            raise NetworkConfigError("network.view_size must be in 2..32")
        if (
            isinstance(self.light_stream_budget, bool)
            or not isinstance(self.light_stream_budget, int)
            or not 1 <= self.light_stream_budget <= MAX_LIGHT_STREAM_BUDGET
        ):
            raise NetworkConfigError(
                f"network.light_stream_budget must be in 1..{MAX_LIGHT_STREAM_BUDGET}"
            )
        if not self.idle_session_seconds > self.rpc_timeout_seconds:
            raise NetworkConfigError(
                "network.idle_session_seconds must exceed network.rpc_timeout_seconds"
            )
        if self.suspect_after_missed_heartbeats < 1:
            raise NetworkConfigError("network.suspect_after_missed_heartbeats must be >= 1")
        if not 1 <= self.sync_batch_size <= 10_000:
            raise NetworkConfigError("network.sync_batch_size must be in 1..10000")
        if not MIN_MESSAGE_BYTES <= self.max_message_bytes <= MAX_MESSAGE_BYTES:
            raise NetworkConfigError("network.max_message_bytes must be in 65536..67108864")
        if (
            isinstance(self.max_blob_bytes, bool)
            or not isinstance(self.max_blob_bytes, int)
            or not 1 <= self.max_blob_bytes <= MAX_BLOB_BYTES
        ):
            raise NetworkConfigError(f"network.max_blob_bytes must be in 1..{MAX_BLOB_BYTES}")
        if (
            isinstance(self.blob_fetch_peers, bool)
            or not isinstance(self.blob_fetch_peers, int)
            or not 1 <= self.blob_fetch_peers <= 16
        ):
            raise NetworkConfigError("network.blob_fetch_peers must be in 1..16")
        if self.blob_store_max_bytes is not None and (
            isinstance(self.blob_store_max_bytes, bool)
            or not isinstance(self.blob_store_max_bytes, int)
            or self.blob_store_max_bytes < 1
        ):
            raise NetworkConfigError(
                "network.blob_store_max_bytes must be a positive integer or None"
            )
        if self.renew_before_seconds >= self.certificate_ttl_seconds:
            raise NetworkConfigError(
                "network.renew_before_seconds must be less than certificate_ttl_seconds"
            )
        lifetimes: dict[str, float] = {}
        for name, seconds in dict(self.role_certificate_ttl_seconds).items():
            try:
                validate_permission_name(name, "network.role_certificate_ttl_seconds")
            except AccessError as error:
                raise NetworkConfigError(str(error)) from error
            if (
                isinstance(seconds, bool)
                or not isinstance(seconds, (int, float))
                or not seconds > self.renew_before_seconds
            ):
                raise NetworkConfigError(
                    f"network.role_certificate_ttl_seconds[{name!r}] must exceed "
                    "renew_before_seconds"
                )
            lifetimes[name] = float(seconds)
        object.__setattr__(self, "role_certificate_ttl_seconds", MappingProxyType(lifetimes))
        if self.dead_after_seconds <= (
            self.heartbeat_interval_seconds * self.suspect_after_missed_heartbeats
        ):
            raise NetworkConfigError(
                "network.dead_after_seconds must exceed heartbeat_interval_seconds * "
                "suspect_after_missed_heartbeats"
            )
        if self.claim_lease_seconds < 3 * self.heartbeat_interval_seconds:
            raise NetworkConfigError(
                "network.claim_lease_seconds must be at least 3 * heartbeat_interval_seconds"
            )


# How the release of a peer compares with the release of this node (see ``NodeView.release``):
# ``newer`` and ``older`` compare the application versions; ``same`` is the same replication plan;
# ``collision`` is the same application version with another replication plan.
ReleaseRelation = Literal["same", "newer", "older", "collision", "unknown"]

ReplicationEventKind = Literal[
    "replication_blocked", "upgrade_required", "peer_outdated", "release_collision"
]


@dataclass(frozen=True)
class ReplicationEvent:
    """One replication event of this node, published on the ``network.replication`` topic of the live feed.

    - ``replication_blocked``: changes of ``node_id`` to ``table`` start to wait for ``reason``.
    - ``upgrade_required``: ``node_id`` runs a newer release of the application.
    - ``peer_outdated``: ``node_id`` runs an older release of the application.
    - ``release_collision``: ``node_id`` announces the application version of this node with
      another replication plan, so the two releases cannot be ordered.
    """

    kind: ReplicationEventKind
    node_id: str
    application_version: str | None = None
    replication_digest: str | None = None
    table: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class QuarantinedChange:
    """One replicated change that waits in the quarantine of this node."""

    origin: str
    sequence: int
    table: str
    primary_key: str
    op: str | None
    reason: str
    schema_fingerprint: str | None
    attempts: int
    first_seen_at: float
    next_attempt_at: float


@dataclass(frozen=True)
class QuarantineSummary:
    """The waiting changes of one origin: a count for each reason, and the oldest arrival."""

    origin: str
    reasons: Mapping[str, int]
    oldest_first_seen_at: float

    @property
    def waiting(self) -> int:
        return sum(self.reasons.values())


@dataclass(frozen=True)
class PeerPrincipal:
    """Authenticated caller identity bound to ``self.current_user`` for peer calls.

    ``certificate`` is the verified certificate of the calling node.
    """

    node_id: str
    granted: tuple[str, ...]
    tenant: str | None
    is_superuser: bool = False
    is_active: bool = True
    certificate: "Certificate | None" = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class MemberStatus:
    """What this node knows about one member certificate."""

    node_id: str | None
    permissions: tuple[str, ...]
    tenant: str | None
    state: Literal["valid", "revoked", "superseded", "expired", "invalid"]


@dataclass(frozen=True)
class NodeView:
    """Read-only view of one node in the address book."""

    node_id: str
    application: str | None
    permissions: tuple[str, ...]
    labels: tuple[str, ...]
    state: Literal["self", "connected", "alive", "suspect", "dead", "incompatible"]
    path: Literal["direct", "relay", "local", "unknown"] | None
    rtt_ms: int | None
    advertised: Mapping[str, Any]
    last_seen_at: float | None
    protocol: int | None = None
    protocols: tuple[int, ...] = ()
    stackemic_version: str | None = None
    application_version: str | None = None
    replication_digest: str | None = None
    view: bool = False
    release: ReleaseRelation | None = None
    #: The queues and resources of a node that publishes its capacity.
    queues: tuple[str, ...] = ()
    resources: NodeResources = field(default_factory=NodeResources)


@dataclass(frozen=True)
class LightSessionView:
    """One live light session on this full member. Local state: never replicated."""

    node_id: str
    application: str | None
    permissions: tuple[str, ...]
    labels: tuple[str, ...]
    path: Literal["direct", "relay", "local", "unknown"] | None
    rtt_ms: int | None
    connected_at: float
    last_seen_at: float
    expires_at: float


@dataclass(frozen=True)
class LightMemberView:
    """One light member that this admin admitted, from its grant."""

    node_id: str
    application: str
    roles: tuple[str, ...]
    labels: tuple[str, ...]
    issued_at: float | None
    expires_at: float | None
    revoked: bool


# The state of the node network in one process: ``joined`` while it runs, ``not_joined`` after a
# served start without membership files, ``membership_invalid`` after a served start with
# membership files that cannot be used, ``stopped`` otherwise.
NetworkState = Literal["stopped", "not_joined", "membership_invalid", "joined"]


@dataclass(frozen=True)
class MembershipState:
    """This node's own standing in the network.

    ``revoked`` comes from the revocation list that this node holds, or from a peer that
    refused this node because the admin revoked it (``refused_by``). ``reason`` names the
    revocation.
    """

    state: Literal["member", "revoked"]
    reason: str | None = None
    revoked_at: float | None = None
    refused_by: str | None = None


def validate_network_access(network: Network, access: Access) -> tuple[str, ...]:
    """The permissions of ``network.roles``. The model must declare every permission name."""

    try:
        granted = access.expand(network.roles, label="network.roles")
    except AccessError as error:
        raise NetworkConfigError(str(error)) from error
    named = [
        ("network.job_permissions", network.job_permissions),
        ("network.data_permissions", network.data_permissions),
        ("network.claim_permissions", network.claim_permissions),
        *(
            (f"network.lease_permissions[{prefix!r}]", values)
            for prefix, values in network.lease_permissions.items()
        ),
        *(
            (f"network.services[{name!r}].permissions", service.permissions)
            for name, service in network.services.items()
        ),
    ]
    for label, values in named:
        for name in values:
            if name not in access.vocabulary:
                raise NetworkConfigError(
                    f"{label} names {name!r}, which Stackemic(access=...) does not declare"
                )
    if network.queues and not set(network.claim_permissions) & set(granted):
        raise NetworkConfigError(
            "network.queues needs a permission of network.claim_permissions in network.roles"
        )
    return granted


__all__ = [
    "MembershipState",
    "NetworkState",
    "Network",
    "MemberStatus",
    "NodeView",
    "PeerPrincipal",
    "QuarantineSummary",
    "QuarantinedChange",
    "ReleaseRelation",
    "ReplicationEvent",
    "ReplicationEventKind",
    "ReplicationPolicy",
    "Service",
    "POLICIES",
    "MAX_BLOB_BYTES",
    "MAX_MESSAGE_BYTES",
    "MIN_MESSAGE_BYTES",
    "NODE_QUEUE_PATTERN",
    "QUEUE_PATTERN",
    "endpoint_label",
    "is_route_name",
    "validate_network_access",
    "validate_queue_name",
]
