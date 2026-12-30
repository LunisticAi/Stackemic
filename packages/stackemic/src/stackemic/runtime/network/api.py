from __future__ import annotations

import math
import os
import uuid
from collections.abc import Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator, Literal, Mapping

from stackemic.core.identity.tenancy import current_tenant
from stackemic.core.session.proxy import Session
from stackemic.mesh import (
    BlobCollection,
    BlobRef,
    Certificate,
    CertificateSupersededError,
    LightMemberView,
    LightSessionView,
    MembershipError,
    MembershipState,
    MemberStatus,
    NetworkTransactionError,
    NodeView,
    PeerChannel,
    PeerRevokedError,
    ProtocolError,
    QuarantinedChange,
    QuarantineSummary,
)
from stackemic.mesh.admission import JobOffer, validate_requirements
from stackemic.mesh.config import NetworkState
from stackemic.mesh.resources import CapacityRefusal, JobDemand
from stackemic.mesh.routing import Placement, RoutingStrategy, most_room, place
from stackemic.runtime.jobs.context import JobStatus

from .blobs import fetch_tree, put_tree, read_collection
from .opening import PeerOpening, PeerValueStream
from .replication import quarantine
from .rpc import route_kind

if TYPE_CHECKING:
    from stackemic.core.contracts.config import RouteSpec

    from .forwarding import PeerForward
    from .runtime import NetworkRuntime


def _before_network_wait(operation: str) -> None:
    """Free the pooled connection of the request before it waits for another node.

    A request that waits for a peer must not hold a connection of the pool: when the peer does
    not answer, the waiting requests would hold the whole pool. A read-only transaction ends here
    (``Session.release_read_transaction``); uncommitted writes are refused, because only a
    commit can free their connection.
    """

    if Session.holds_write_transaction():
        raise NetworkTransactionError(
            f"{operation} waits for another node, and this request holds uncommitted "
            "writes; call it before the request writes rows, or after Session.commit() "
            "commits them"
        )
    Session.release_read_transaction()


def _released(operation: str, opener: Callable[[], Any]) -> Any:
    _before_network_wait(operation)
    return opener()


class BlobAPI:
    """The ``self.network.blobs`` surface.

    Every method applies the current tenant scope and raises ``NetworkNotRunningError`` in a
    process that did not start the node, such as a CLI worker; put, fetch, and delete refuse to
    run inside an open write transaction. Async methods run on the loop of the node network.

    A started node that has not joined a network (or whose membership cannot be used) keeps and
    reads its own blobs. There, ``fetch`` and ``fetch_tree`` raise ``MembershipError`` for a blob
    that this node does not hold.
    """

    def __init__(self, runtime: "NetworkRuntime") -> None:
        self._runtime = runtime

    async def put(self, source: bytes | bytearray | memoryview | os.PathLike[str]) -> BlobRef:
        self._runtime.require_blob_store("blob put")
        _before_network_wait("blob put")
        scope = current_tenant()
        return await self._runtime.on_loop(lambda: self._runtime.blobs.put(source, scope=scope))

    async def fetch(self, ref: BlobRef, *, nodes: Sequence[str] | None = None) -> Path:
        self._runtime.require_blob_store("blob fetch")
        _before_network_wait("blob fetch")
        scope = current_tenant()
        return await self._runtime.on_loop(
            lambda: self._runtime.blobs.fetch(ref, scope=scope, nodes=nodes)
        )

    async def put_tree(self, directory: os.PathLike[str]) -> BlobRef:
        """Put a directory as a collection and return the ref of its manifest."""

        self._runtime.require_blob_store("blob put_tree")
        _before_network_wait("blob put_tree")
        scope = current_tenant()
        return await self._runtime.on_loop(
            lambda: put_tree(self._runtime.blobs, Path(directory), scope=scope)
        )

    async def fetch_tree(
        self, ref: BlobRef, destination: os.PathLike[str], *, nodes: Sequence[str] | None = None
    ) -> Path:
        """Fetch a collection into ``destination``, which must not exist; all or nothing."""

        self._runtime.require_blob_store("blob fetch_tree")
        _before_network_wait("blob fetch_tree")
        scope = current_tenant()
        return await self._runtime.on_loop(
            lambda: fetch_tree(
                self._runtime.blobs, ref, Path(destination), scope=scope, nodes=nodes
            )
        )

    def read_collection(self, ref: BlobRef) -> BlobCollection:
        """Read a manifest that this node holds."""

        self._runtime.require_blob_store("blob read_collection")
        return read_collection(self._runtime.blobs, ref, scope=current_tenant())

    def has(self, sha256: str) -> bool:
        self._runtime.require_blob_store("blob has")
        return self._runtime.blobs.has(sha256, scope=current_tenant())

    def path(self, sha256: str) -> Path:
        self._runtime.require_blob_store("blob path")
        return self._runtime.blobs.path(sha256, scope=current_tenant())

    async def pin(self, sha256: str) -> None:
        """Protect the blob from garbage collection."""

        self._runtime.require_blob_store("blob pin")
        _before_network_wait("blob pin")
        scope = current_tenant()
        await self._runtime.on_loop(
            lambda: self._runtime.blobs.pin(sha256, scope=scope, pinned=True)
        )

    async def unpin(self, sha256: str) -> None:
        self._runtime.require_blob_store("blob unpin")
        _before_network_wait("blob unpin")
        scope = current_tenant()
        await self._runtime.on_loop(
            lambda: self._runtime.blobs.pin(sha256, scope=scope, pinned=False)
        )

    def holders(self, sha256: str) -> tuple[str, ...]:
        """The other nodes that hold the blob in the current tenant scope."""

        self._runtime.require_blob_store("blob holders")
        return self._runtime.blobs.holders(sha256, scope=current_tenant())

    async def delete(self, sha256: str) -> bool:
        self._runtime.require_blob_store("blob delete")
        _before_network_wait("blob delete")
        scope = current_tenant()
        return await self._runtime.on_loop(lambda: self._runtime.blobs.delete(sha256, scope=scope))


def _placements(
    runtime: "NetworkRuntime", offer: JobOffer, strategy: RoutingStrategy | None
) -> tuple[Placement, ...]:
    """Every node as a place for ``offer``: the nodes that fit first, the best one at the top."""

    chosen = strategy or most_room
    placed = [
        (place(chosen, offer, node, application=runtime.application), node)
        for node in runtime.peers.nodes()
    ]

    def order(item: "tuple[Placement, NodeView]") -> tuple[bool, float, float, str]:
        placement, node = item
        unmeasured = 0.0 if node.state == "self" else math.inf
        return (
            not placement.fits,
            -(placement.score or 0.0),
            unmeasured if node.rtt_ms is None else node.rtt_ms,
            node.node_id,
        )

    return tuple(placement for placement, _ in sorted(placed, key=order))


class CapacityReservation:
    """Capacity that ``capacity.try_reserve`` reserved. It is held until ``release()``, the end of
    its ``with`` block, or the end of the worker process that reserved it."""

    def __init__(
        self, runtime: "NetworkRuntime", key: tuple[str, ...], card_id: str | None
    ) -> None:
        self._runtime = runtime
        self._key = key
        #: The card that gives the graphics memory; ``None`` without ``gpu_memory_bytes``.
        self.card_id = card_id

    def loaded(
        self, *, memory_bytes: int | None = None, gpu_memory_bytes: int | None = None
    ) -> None:
        """Tell that the memory is in use now, so that the next measurement shows it.

        Until then, the node counts the reserved memory beside the measured one. Without a value,
        all of the reservation is in use. Give the bytes in use when the rest comes later, and call
        it again then.
        """

        self._runtime.work_loaded(self._key, memory_bytes, gpu_memory_bytes)

    def release(self) -> None:
        """Free the capacity. A second call does nothing."""

        self._runtime.work_ended(self._key)

    def __enter__(self) -> "CapacityReservation":
        return self

    def __exit__(self, *_error: object) -> None:
        self.release()


class CapacityAPI:
    """The ``self.network.capacity`` surface: the capacity of this node that other work uses."""

    def __init__(self, runtime: "NetworkRuntime") -> None:
        self._runtime = runtime

    @contextmanager
    def reserve(self, *, cpus: float = 0, memory_bytes: int = 0, gpu: int = 0) -> Iterator[None]:
        """Count work that is not a job until the block ends.

        It counts at once, whether it fits or not, and never waits.
        """

        runtime = self._runtime
        if runtime.ledger is None:
            raise RuntimeError("capacity.reserve() needs Network(capacity=...)")
        demand = JobDemand.of({"cpus": cpus, "memory_bytes": memory_bytes, "gpu": gpu})
        key = ("work", uuid.uuid4().hex)
        runtime.work_started(key, demand)
        try:
            yield
        finally:
            runtime.work_ended(key)

    def try_reserve(
        self,
        *,
        cpus: float = 0,
        memory_bytes: int = 0,
        gpu: int = 0,
        gpu_memory_bytes: int = 0,
        gpu_vendor: str | None = None,
        card_id: str | None = None,
    ) -> CapacityReservation | CapacityRefusal:
        """Reserve all of this capacity for work that is not a job, or nothing.

        ``gpu_memory_bytes`` is on one card: ``card_id``, or a card that the node chooses.
        ``gpu_vendor``, for example ``"nvidia"``, limits it to the cards of one vendor. The answer
        is true with a reservation, and false with the reason of a refusal. It never waits.
        """

        runtime = self._runtime
        if runtime.ledger is None:
            raise RuntimeError("capacity.try_reserve() needs Network(capacity=...)")
        demand = JobDemand.of(
            {
                "cpus": cpus,
                "memory_bytes": memory_bytes,
                "gpu": gpu,
                "gpu_memory_bytes": gpu_memory_bytes,
                "gpu_vendor": gpu_vendor,
            }
        )
        if card_id is not None and not gpu_memory_bytes:
            raise ValueError("card_id needs gpu_memory_bytes")
        key = ("work", uuid.uuid4().hex)
        answer = runtime.take_work(key, demand, card_id)
        if isinstance(answer, CapacityRefusal):
            return answer
        return CapacityReservation(runtime, key, answer.card_id)


class NetworkJobsAPI:
    """The ``self.network.jobs`` surface: routed jobs on their origin, and the room of this runner."""

    def __init__(self, runtime: "NetworkRuntime") -> None:
        self._runtime = runtime

    def admission_changed(self) -> None:
        """Tell this runner that it may now admit jobs that it refused: it asks for them at once.

        Call it from any thread and as often as the load falls: calls that come together run once.
        The runner does the same itself when an admitted job ends. It does nothing on a node that
        pulls no queue and has no capacity.
        """

        self._runtime.admission_changed()

    def explain(self, job_id: str) -> tuple[Placement, ...]:
        """Why the queued job ``job_id`` of this origin does or does not fit each node.

        ``()`` when no job with this ID waits for a runner.
        """

        runtime = self._runtime
        runtime.require_running("jobs explain")
        offer = runtime.dispatch.queued_offer(str(job_id))
        if offer is None:
            return ()
        return _placements(runtime, offer, runtime.app.jobs.policy_of(offer.operation).routing)

    async def get(self, job_id: str, *, origin: str) -> JobStatus | None:
        """The status of a routed job, from ``origin``; ``None`` when the origin has no such job."""

        self._runtime.require_running("jobs get")
        _before_network_wait("jobs get")
        return await self._runtime.on_loop(
            lambda: self._runtime.routed_job("jobs.status", str(job_id), origin, None)
        )

    async def cancel(
        self, job_id: str, *, origin: str, reason: str | None = None
    ) -> JobStatus | None:
        """Cancel a routed job on ``origin``; the runner learns it on its next renew."""

        self._runtime.require_running("jobs cancel")
        _before_network_wait("jobs cancel")
        return await self._runtime.on_loop(
            lambda: self._runtime.routed_job("jobs.cancel", str(job_id), origin, reason)
        )


class QuarantineAPI:
    """The ``self.network.quarantine`` surface: the replicated changes that wait on this node.

    It reads and writes the database of this node, so it works in every process, also where the
    node network does not run. A selection argument left at ``None`` matches every value.
    """

    def __init__(self, runtime: "NetworkRuntime") -> None:
        self._runtime = runtime

    def summary(self) -> tuple[QuarantineSummary, ...]:
        """For each origin: how many changes wait for each reason, and the oldest arrival."""

        with self._runtime.session() as session:
            rows = quarantine.summary(session)
        return tuple(
            QuarantineSummary(row["origin"], dict(row["reasons"]), float(row["oldest"]))
            for row in rows
        )

    def list(
        self,
        *,
        origin: str | None = None,
        table: str | None = None,
        reason: str | None = None,
        fingerprint: str | None = None,
        limit: int = 100,
    ) -> tuple[QuarantinedChange, ...]:
        """The waiting changes of the selection, in origin and sequence order, at most ``limit``."""

        if limit < 1:
            raise ValueError("limit must be positive")
        selection = quarantine.Selection(origin, table, reason, fingerprint)
        with self._runtime.session() as session:
            rows = quarantine.entries(session, selection, limit=limit)
        return tuple(
            QuarantinedChange(
                origin=row["origin_node"],
                sequence=int(row["origin_seq"]),
                table=row["table_name"],
                primary_key=row["primary_key"],
                op=row["op"],
                reason=row["reason"],
                schema_fingerprint=row["fingerprint"],
                attempts=int(row["attempts"]),
                first_seen_at=float(row["first_seen_at"]),
                next_attempt_at=float(row["next_attempt_at"]),
            )
            for row in rows
        )

    def discard(
        self,
        *,
        origin: str | None = None,
        table: str | None = None,
        reason: str | None = None,
        fingerprint: str | None = None,
        everything: bool = False,
    ) -> int:
        """Remove the waiting changes of the selection; return how many.

        The changes that waited behind them are retried at once. An empty selection removes
        nothing unless ``everything`` is true. It runs its own write transaction, so it refuses to
        run while the request holds uncommitted writes.
        """

        selection = quarantine.Selection(origin, table, reason, fingerprint)
        if selection.is_empty and not everything:
            raise ValueError(
                "name an origin, a table, a reason, or a fingerprint, or pass everything=True"
            )
        if Session.holds_write_transaction():
            raise NetworkTransactionError(
                "quarantine discard writes in its own transaction, and this request holds "
                "uncommitted writes; call it after Session.commit()"
            )
        with self._runtime.boundary() as session:
            return quarantine.discard(session, selection, self._runtime.now())


class NetworkAPI:
    """The ``self.network`` surface for endpoints and jobs.

    Only the runtime service runs the node network. In another process, such as a CLI worker,
    every member except ``node_id``, ``running``, ``quarantine``, and ``owner_of`` raises
    ``NetworkNotRunningError``.

    Peer work runs on the loop of the node network. An endpoint on another loop, such as one
    that ``astack`` runs on the execution portal, awaits the result there; the channels and
    forwards it opens run their methods on that loop too.
    """

    def __init__(self, runtime: "NetworkRuntime") -> None:
        self._runtime = runtime
        self._blobs = BlobAPI(runtime)
        self._jobs = NetworkJobsAPI(runtime)
        self._capacity = CapacityAPI(runtime)
        self._quarantine = QuarantineAPI(runtime)

    @property
    def node_id(self) -> str:
        return self._runtime.node_id

    @property
    def running(self) -> bool:
        """Whether this process runs the node network (the runtime service does)."""

        return self._runtime.running

    @property
    def state(self) -> NetworkState:
        """``joined``, ``not_joined`` (this process started the node before it joined),
        ``membership_invalid`` (it started the node with membership files that cannot be used;
        ``membership_reason`` says why), or ``stopped``."""

        return self._runtime.state

    @property
    def membership_reason(self) -> str | None:
        """Why the membership files cannot be used, while the state is ``membership_invalid``."""

        return self._runtime.membership_reason

    @property
    def holds_data(self) -> bool:
        """Whether this node reads and writes replicated data."""

        return self._runtime.holds_data

    @property
    def is_admin(self) -> bool:
        """Whether this node is the network admin."""

        from . import membership

        return membership.is_admin(self._runtime)

    def member_status(self, certificate: str) -> MemberStatus:
        """Check a stored member certificate against this node's network, clock and revocations."""

        self._runtime.require_running("member_status()")
        try:
            parsed = Certificate.from_json(certificate)
        except (ProtocolError, MembershipError, ValueError, TypeError, KeyError):
            return MemberStatus(None, (), None, "invalid")
        state: Literal["valid", "revoked", "superseded", "expired", "invalid"] = "valid"
        try:
            self._runtime.verify(parsed)
        except PeerRevokedError:
            state = "revoked"
        except CertificateSupersededError:
            state = "superseded"
        except (MembershipError, ProtocolError):
            state = "expired" if parsed.expires_at <= self._runtime.now() else "invalid"
        return MemberStatus(parsed.node, tuple(parsed.permissions), parsed.tenant, state)

    @property
    def blobs(self) -> BlobAPI:
        return self._blobs

    @property
    def jobs(self) -> NetworkJobsAPI:
        return self._jobs

    @property
    def quarantine(self) -> QuarantineAPI:
        """The replicated changes that wait on this node; it works without the running network."""

        return self._quarantine

    @property
    def capacity(self) -> CapacityAPI:
        return self._capacity

    def rank(
        self,
        operation: Callable[..., Any],
        *,
        requirements: Mapping[str, Any] | None = None,
        strategy: RoutingStrategy | None = None,
    ) -> tuple[Placement, ...]:
        """Every node as a place for ``operation``, a ``@job`` method or an endpoint method.

        The nodes that fit come first, the best one at the top. ``strategy`` replaces the
        routing of the operation. An endpoint that is not a job has no queue.
        """

        runtime = self._runtime
        runtime.require_running("rank()")
        jobs = runtime.app.jobs
        spec = jobs.spec_of(operation)
        if spec is None:
            operation_id = runtime.route_for(operation).id
            queue, declared = "", {}
            routing = runtime.app._root_job_policy.routing
        else:
            operation_id = spec.id
            queue = "" if spec.queue == "local" else spec.queue
            declared = spec.requirements
            routing = spec.policy.routing
        offer = JobOffer(
            origin_node=runtime.node_id,
            dispatch_id="",
            operation=operation_id,
            queue=queue,
            requirements=validate_requirements({**declared, **(requirements or {})}),
            created_at=runtime.now(),
        )
        return _placements(runtime, offer, strategy or routing)

    def nodes(self) -> tuple[NodeView, ...]:
        self._runtime.require_running("nodes()")
        return self._runtime.peers.nodes()

    def light_members(self) -> tuple[LightMemberView, ...]:
        """The light members that this admin admitted, online or not; it works without the running network."""

        from . import membership

        return membership.light_members(self._runtime)

    def light_sessions(self) -> tuple[LightSessionView, ...]:
        """The light sessions that this full member holds now; the list is local and never replicated."""

        self._runtime.require_running("light_sessions()")
        return self._runtime.peers.light_sessions()

    async def advertise(self, key: str, value: Any) -> None:
        """Set what this node advertises under ``key``; ``None`` removes it.

        The key must be in ``Network(advertised_keys=...)``, or in the ``advertised_keys`` of a
        contribution. A value that is not JSON raises ``ValueError``. A map of values larger than
        16 KiB raises ``AdvertisementTooLargeError``, and the earlier values stay.
        """

        self._runtime.require_running("advertise()")

        async def apply() -> None:
            self._runtime.peers.set_advertised(key, value)

        await self._runtime.on_loop(apply)

    @property
    def membership(self) -> MembershipState:
        """This node's standing: ``revoked`` tells a revocation from peers that are offline."""

        self._runtime.require_running("membership")
        return self._runtime.membership_state()

    async def call(
        self, node_id: str, endpoint: Callable[..., Any], payload: Mapping[str, Any] | None = None
    ) -> Any:
        """Call an endpoint method such as ``Runner.status`` on another node."""

        self._runtime.require_running("call()")
        route = self._runtime.route_for(endpoint)
        _before_network_wait("call()")
        return await self._runtime.on_loop(
            lambda: self._runtime.call_route(node_id, route, payload or {})
        )

    def owner_of(self, model: type, row_id: str) -> str:
        return self._runtime.owner_of(model, row_id)

    async def call_owner(
        self,
        model: type,
        row_id: str,
        endpoint: Callable[..., Any],
        payload: Mapping[str, Any] | None = None,
    ) -> Any:
        """Run an endpoint method on the node that owns a row of a replicated model."""

        self._runtime.require_running("call_owner()")
        _before_network_wait("call_owner")
        route = self._runtime.route_for(endpoint)
        return await self._runtime.on_loop(
            lambda: self._runtime.call_owner(model, row_id, route, payload or {})
        )

    def open_stream(
        self, node_id: str, endpoint: Callable[..., Any], payload: Mapping[str, Any] | None = None
    ) -> PeerOpening[PeerChannel]:
        """Open a stream to a streaming or WebSocket endpoint method of another node."""

        self._runtime.require_running("open_stream()")
        runtime = self._runtime
        route = runtime.route_for(endpoint)
        return PeerOpening(
            lambda: _released(
                "open_stream()",
                lambda: runtime.on_loop(lambda: runtime.open_route(node_id, route, payload or {})),
            )
        )

    def stack(self, node_id: str, stack_cls: type[Any]) -> Any:
        """The methods of ``stack_cls``, run on ``node_id``.

        SSE stream methods return a PeerOpening of values; WebSocket methods return a
        PeerOpening of a PeerChannel.
        """

        from stackemic.runtime.serve.in_process import InProcessStackFacade

        self._runtime.require_running("stack()")
        runtime = self._runtime

        def invoke(route: "RouteSpec", payload: dict[str, Any]) -> Any:
            if route_kind(route) == "call":
                return _released(
                    "stack()",
                    lambda: runtime.on_loop(lambda: runtime.call_route(node_id, route, payload)),
                )
            if route_kind(route) == "stream":

                async def open_values() -> PeerValueStream:
                    return PeerValueStream(await runtime.open_route(node_id, route, payload))

                return PeerOpening(
                    lambda: _released("stack()", lambda: runtime.on_loop(open_values))
                )
            return PeerOpening(
                lambda: _released(
                    "stack()",
                    lambda: runtime.on_loop(lambda: runtime.open_route(node_id, route, payload)),
                )
            )

        return InProcessStackFacade(runtime.app, stack_cls, async_mode=True, invoke=invoke)

    def forward(
        self,
        node_id: str,
        service: str,
        *,
        port: int = 0,
        unix_path: Path | None = None,
        allow_local_users: bool = False,
    ) -> "PeerOpening[PeerForward]":
        self._runtime.require_running("forward()")
        runtime = self._runtime
        return PeerOpening(
            lambda: _released(
                "forward()",
                lambda: runtime.on_loop(
                    lambda: runtime.forward(
                        node_id,
                        service,
                        port=port,
                        unix_path=unix_path,
                        allow_local_users=allow_local_users,
                    )
                ),
            )
        )


__all__ = ["BlobAPI", "NetworkAPI"]
