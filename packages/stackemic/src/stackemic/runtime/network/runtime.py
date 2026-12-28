from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import asdict, replace
from pathlib import Path
from typing import (
    Any,
    Awaitable,
    Callable,
    Iterator,
    Literal,
    Mapping,
    Sequence,
    TypeGuard,
    TypeVar,
)

import anyio
from sqlalchemy import event, select, text

from stackemic.access import Access, ResolvedGrant
from stackemic.core.context.endpoint import get_current_endpoint_context
from stackemic.core.contracts.changes import RowChange
from stackemic.databases.sqlite_locks import database_owner
from stackemic.mesh import (
    Certificate,
    MembershipError,
    MembershipState,
    Network,
    NetworkConfigError,
    NetworkError,
    NetworkNotRunningError,
    PeerCallError,
    PeerChannel,
    PeerRevokedError,
    PeerUnauthorizedError,
    ProtocolError,
)
from stackemic.mesh.admission import validate_labels
from stackemic.mesh.certificates import verify_certificate
from stackemic.mesh.config import (
    QUEUE_PATTERN,
    NetworkState,
    ReplicationEvent,
    endpoint_label,
    validate_network_access,
    validate_queue_name,
)
from stackemic.mesh.framing import CLOSE_GOING_AWAY
from stackemic.mesh.identity import (
    ADMIN_ID_FILE,
    CERTIFICATE_FILE,
    NETWORK_KEY_FILE,
    NETWORK_PUBLIC_FILE,
    public_id,
    read_private_text,
    valid_node_id,
)
from stackemic.mesh.loop import run_on_loop
from stackemic.mesh.protocol import PEER_PROTOCOLS
from stackemic.mesh.resources import CapacityRefusal, JobDemand
from stackemic.mesh.schema import NETWORK_REVOCATIONS_TABLE
from stackemic.runtime.jobs.context import JobStatus, public_job_key
from stackemic.runtime.leases.authority import LeaseAuthority
from stackemic.runtime.leases.clock import boot_clock

from . import leases, membership
from .api import NetworkAPI
from .blobs import BlobService, BlobStore
from .capacity import CapacityGrant, CapacityLedger, CapacityMonitor
from .dispatch import (
    MAX_OFFER_SKIP,
    MAX_RENEW_ITEMS,
    MAX_RUNNER_OPERATIONS,
    QUEUED_CHANGED_KEY,
    DispatchClient,
    DispatchStore,
    job_status_from_wire,
    job_status_to_wire,
)
from .files_sync import FileSync
from .forwarding import PeerForward, ServiceGateway
from .owners import owner_of
from .peers import PeerManager
from .replication import ReplicationPlan
from .replication.audit import record_unlogged_rows
from .replication.resend import resend_stale_rows
from .replication.sync import ReplicationSync
from .rpc import (
    ExposedRoute,
    OperationRegistry,
    build_exposed,
    execute_peer_call,
    refuse_as_peer,
    request,
    route_kind,
    run_peer_route,
)
from .streams import PeerStreamService, open_route_stream
from .vectors import ReplicatedVectorBackend, VectorReplica, network_vector_models
from .versions import NodeVersions, node_versions

logger = logging.getLogger("stackemic.network")
T = TypeVar("T")
_NOT_JOINED = "Node has not joined a network; run stackemic network join"

# The shortest time between two ``replication_blocked`` reports of one origin, table, and reason.
BLOCKED_REPORT_INTERVAL_SECONDS = 3600.0


def _is_revision(value: object) -> TypeGuard[int]:
    # SQLite stores an integer in at most 64 bits.
    return isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**63


def _revocation_text(node_id: str, row: Mapping[str, Any] | None) -> str:
    if row is None:
        return f"node {node_id} is revoked by the network admin"
    reason = row.get("reason") or "no reason recorded"
    return (
        f"node {node_id} is revoked by the network admin "
        f"(revocation {row['id']} at {float(row['revoked_at']):.0f}: {reason})"
    )


class NetworkRuntime:
    """One node of the peer-to-peer network, owned by one Stackemic application."""

    def __init__(
        self, app: Any, config: Network, *, key_dir: Path, blob_dir: Path, node_seed: bytes
    ) -> None:
        self.app = app
        self.config = config
        self.access: Access = app.access
        self.configured_permissions: frozenset[str] = frozenset(
            validate_network_access(config, self.access)
        )
        self.key_dir = Path(key_dir)
        self.blob_dir = Path(blob_dir)
        self.node_seed = node_seed
        self.node_id = public_id(node_seed)
        self.application = str(getattr(app, "project_key", None) or app.name)
        # What this node announces in its hello. Tests and the end-to-end app change these two
        # attributes before the network starts.
        self.protocols: tuple[int, ...] = PEER_PROTOCOLS
        self.versions: NodeVersions = node_versions(self.application)
        self.network_id: str | None = None
        self._admin_id: str | None = None
        self.certificate: Certificate | None = None
        # The clock of the lease deadlines of this node; tests replace it per node. The authority
        # exists only on the admin, after ``start()``.
        self.lease_clock: Callable[[], float] = boot_clock
        self.lease_authority: LeaseAuthority | None = None
        # The last peer that refused this node because the admin revoked it.
        self._revocation_refusal: MembershipState | None = None
        # The revocation list, held in memory while the network runs, so that the event loop
        # never reads it from the database (see ``refresh_revocations``).
        self._revocation_rows: tuple[Mapping[str, Any], ...] | None = None
        self._revocation_lock = threading.Lock()
        self._revocations_noted = 0
        self._renewal_requested = False
        # The last renewal failure that this node logged, until a renewal succeeds.
        self._renewal_failure: str | None = None
        # On the admin, what the last renewal of each member ignored of its grant.
        self._ignored_names: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {}
        self._running = False
        self._relay: Callable[..., None] | None = None
        self._ask: Callable[..., Future[Any]] | None = None
        # Why a served node runs without the network: ``not_joined`` (it holds no membership file)
        # or ``membership_invalid`` (its membership files cannot be used). None otherwise.
        self._standby: Literal["not_joined", "membership_invalid"] | None = None
        # The error that makes the membership unusable, while the state is ``membership_invalid``.
        self.membership_reason: str | None = None
        # The loop that runs the node network; its peer state works on no other loop.
        self._loop: asyncio.AbstractEventLoop | None = None
        self._admission_change_waits = False
        self.registry = OperationRegistry()
        self.peers = PeerManager(self, self.registry)
        self._tasks: list[asyncio.Task[Any]] = []
        self._exposed: dict[str, ExposedRoute] = {}
        self._api: NetworkAPI | None = None
        self.streams = PeerStreamService(self)
        self.services = ServiceGateway(self)
        self.channels: set[PeerChannel] = set()
        self.forwards: set[PeerForward] = set()
        self.dispatch_client = DispatchClient(self)
        self.replication_plan: ReplicationPlan | None = None
        # When the quarantine cap last made every cursor start again (see ``apply``).
        self.cursors_restarted_at: float | None = None
        # When each ``(origin, table, reason)`` last raised ``replication_blocked``.
        self._blocked_reported_at: dict[tuple[str, str, str], float] = {}
        self.replication = ReplicationSync(self)
        self.files_sync = FileSync(self, app.files)
        self.blobs = BlobService(self, BlobStore(self, self.blob_dir, config.max_blob_bytes))
        self.vector_replica: VectorReplica | None = None
        jobs = getattr(app, "jobs", None)
        self.ledger: CapacityLedger | None = None
        if config.capacity is not None:
            self.ledger = CapacityLedger(config.capacity, slots_free=self._slots_free)
        self.monitor = CapacityMonitor(self, self.ledger)
        self.dispatch = DispatchStore(
            engine=app.database_runtime.engine,
            session_factory=app.database_runtime.session_local,
            application=self.application,
            node_id=self.node_id,
            claim_lease_seconds=config.claim_lease_seconds,
            sqlite_busy_timeout_seconds=(
                jobs.config.sqlite_busy_timeout_seconds if jobs is not None else 0.05
            ),
        )

    def wrap_vector_backend(self) -> None:
        """Put the replicated backend in front of the local vector backend of the application.

        A write to an index with a network scope is a replicated row; only the replica writes that
        index locally. An application without such an index keeps its local backend. The boot
        calls this once, after it built the local backend.
        """

        local = getattr(self.app, "vector_backend", None)
        indexes = network_vector_models(self.app)
        if local is None or self.vector_replica is not None or not indexes:
            return
        self.vector_replica = VectorReplica(self, local)
        self.app.vector_backend = ReplicatedVectorBackend(local, self, frozenset(indexes))

    @property
    def permissions(self) -> frozenset[str]:
        """The permissions of this node: those of its certificate, or configured before it joins."""

        certificate = self.certificate
        if certificate is not None:
            return frozenset(certificate.permissions)
        return self.configured_permissions

    def has_permission(self, permission: str | None) -> bool:
        """Whether this node has ``permission`` (always true for ``None``)."""

        return permission is None or permission in self.permissions

    @property
    def holds_data(self) -> bool:
        """Whether this node reads and writes replicated data (a permission in ``data_permissions``)."""

        return bool(set(self.config.data_permissions) & self.permissions)

    def changes_applied(self, changes: Sequence[RowChange]) -> None:
        """Give applied remote changes to the change hooks and to the file synchronization."""

        if not changes:
            return
        dispatcher = getattr(self.app, "_change_dispatcher", None)
        if dispatcher is not None:
            dispatcher.dispatch(changes)
        self.files_sync.applied(changes)
        if self.vector_replica is not None:
            self.vector_replica.applied(changes)

    def replication_event(self, event: ReplicationEvent) -> None:
        """Publish ``event`` on the ``network.replication`` topic; the key is the node ID."""

        self.app.live.publish(
            "network.replication",
            key=event.node_id,
            data={name: value for name, value in asdict(event).items() if name != "node_id"},
        )

    def report_waiting(
        self, waiting: Sequence[tuple[str, str, str]], *, now: float | None = None
    ) -> None:
        """Log and report the ``(origin, table, reason)`` groups of changes that start to wait.

        A ``blocked`` change waits behind an older change of its row, whose reason is reported.
        Each group is reported at most once in ``BLOCKED_REPORT_INTERVAL_SECONDS``.
        """

        now = self.now() if now is None else now
        for origin, table, reason in dict.fromkeys(waiting):
            if reason == "blocked":
                continue
            key = (origin, table, reason)
            last = self._blocked_reported_at.get(key)
            if last is not None and now - last < BLOCKED_REPORT_INTERVAL_SECONDS:
                continue
            self._blocked_reported_at[key] = now
            logger.warning("changes of node %s to %s wait in quarantine: %s", origin, table, reason)
            self.replication_event(
                ReplicationEvent(
                    kind="replication_blocked", node_id=origin, table=table, reason=reason
                )
            )

    @property
    def running(self) -> bool:
        """Whether this process runs the node network: between ``start()`` and ``stop()``."""

        return self._running

    @property
    def state(self) -> NetworkState:
        """``joined`` while the network runs, ``not_joined`` when this process started the node
        before it joined a network, ``membership_invalid`` when it started the node with
        membership files that cannot be used (``membership_reason`` says why), and ``stopped``
        otherwise."""

        if self._running:
            return "joined"
        return self._standby or "stopped"

    async def on_loop(self, opener: Callable[[], Awaitable[T]]) -> T:
        """Await ``opener()`` on the loop that runs the node network, from any caller loop."""

        return await run_on_loop(self._loop, opener)

    def require_member(self, operation: str) -> None:
        """Refuse ``operation`` when this process started the node without a usable membership."""

        if self._standby == "not_joined":
            raise MembershipError(f"{operation} needs network membership. {_NOT_JOINED}.")
        if self._standby == "membership_invalid":
            raise MembershipError(f"{operation} needs network membership. {self.invalid_text()}")

    def invalid_text(self) -> str:
        """Why the membership of this node cannot be used, and what repairs it."""

        if (self.key_dir / NETWORK_KEY_FILE).is_file():
            repair = (
                "Run stackemic network init on this node to sign a new certificate with its "
                "network key, then restart."
            )
        else:
            repair = (
                "Join the network again with a new invite (stackemic network join <ticket>), "
                "then restart."
            )
        return f"The membership of this node cannot be used: {self.membership_reason}. {repair}"

    def require_blob_store(self, operation: str) -> None:
        """Refuse ``operation`` in a process that did not start the node.

        A started node uses its own blobs in every state; only a blob that it does not hold
        needs a peer (see ``BlobService.fetch``).
        """

        if self._standby is None:
            self.require_running(operation)

    def require_running(self, operation: str) -> None:
        self.require_member(operation)
        if not self._running:
            raise NetworkNotRunningError(
                f"{operation} needs the node network, and it does not run in this process. "
                "Only the runtime service runs the node network: a CLI worker command or "
                "offline tooling starts neither the network nor the job worker. Set "
                "run_in='service' on the CLI command or on its Typer application, or call "
                "the endpoint through HTTP or MCP."
            )

    @property
    def exposed(self) -> dict[str, ExposedRoute]:
        return self._exposed

    @property
    def admin_id(self) -> str:
        """ID of the one node that holds the network signing key (the network admin).

        ``network init`` writes it next to the network key and a join copies it from the invite
        ticket. No role that another node reports takes part in this decision.
        """

        if self._admin_id is None:
            value = read_private_text(self.key_dir / ADMIN_ID_FILE).strip()
            if not valid_node_id(value):
                raise MembershipError(f"{ADMIN_ID_FILE} must hold a node ID")
            self._admin_id = value
        return self._admin_id

    @property
    def api(self) -> NetworkAPI:
        if self._api is None:
            self._api = NetworkAPI(self)
        return self._api

    @property
    def requires_eager_jobs(self) -> bool:
        jobs = getattr(self.app, "jobs", None)
        return bool(self.config.queues) or bool(jobs is not None and jobs.config.routes)

    def now(self) -> float:
        return time.time()

    @contextmanager
    def session(self) -> Iterator[Any]:
        session = self.app.database_runtime.session_local()
        try:
            yield session
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    @contextmanager
    def boundary(self) -> Iterator[Any]:
        """One ``BEGIN IMMEDIATE`` write transaction: committed on exit, rolled back on error."""

        session = self.app.database_runtime.session_local()
        try:
            with database_owner("node network", fallback=True):
                session.execute(text("BEGIN IMMEDIATE"))
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def _read_revocations(self) -> tuple[Mapping[str, Any], ...]:
        table = NETWORK_REVOCATIONS_TABLE
        with self.session() as session:
            rows = session.execute(select(table).order_by(table.c.revoked_at)).mappings().all()
        return tuple(dict(row) for row in rows)

    def install_queued_listener(self, session_local: Any) -> None:
        """Tell the network when a commit queued a dispatch row, so that peers hear of it at once."""

        event.listen(session_local, "after_commit", self._after_commit_queued)
        event.listen(session_local, "after_rollback", self._after_rollback_queued)

    def _after_commit_queued(self, session: Any) -> None:
        new_work = session.info.pop(QUEUED_CHANGED_KEY, None)
        if new_work is not None:
            self.queued_changed(new_work=new_work)

    @staticmethod
    def _after_rollback_queued(session: Any) -> None:
        session.info.pop(QUEUED_CHANGED_KEY, None)

    def _slots_free(self) -> int:
        jobs = getattr(self.app, "jobs", None)
        return 0 if jobs is None else int(jobs.slots_free)

    def relay_to(
        self, send: Callable[..., None], ask: Callable[..., Future[Any]] | None = None
    ) -> None:
        """In a worker, count the queued jobs and the reserved capacity in the main process.

        ``ask`` sends a request that the main process answers.
        """

        self._relay = send
        self._ask = ask

    def queued_changed(self, *, new_work: bool) -> None:
        """Count the queued jobs again and update the own record. Safe to call from any thread.

        ``new_work`` tells that a job became claimable (see ``PeerManager.recount_queued``).
        """

        if self._relay is not None:
            self._relay("network.queued", new_work)
            return
        loop = self._loop
        if not self._running or loop is None:
            return
        try:
            loop.call_soon_threadsafe(self._recount_queued, new_work)
        except RuntimeError:
            return

    def admission_changed(self) -> None:
        """Offer the jobs that this runner refused again now. Safe to call from any thread.

        One run on the loop answers all calls that came before it. It does nothing on a node that
        pulls no queue and has no capacity, or while the network does not run.
        """

        loop = self._loop
        if (
            not self._running
            or loop is None
            # Without a queue, a node with capacity can refuse a job that is pinned to it.
            or not (self.config.queues or self.ledger is not None)
            or self._admission_change_waits
        ):
            return
        self._admission_change_waits = True
        try:
            loop.call_soon_threadsafe(self._apply_admission_change)
        except RuntimeError:
            self._admission_change_waits = False

    def _apply_admission_change(self) -> None:
        # Cleared first: a call during the run asks for one more run.
        self._admission_change_waits = False
        if self._running:
            self.dispatch_client.admission_changed()

    def resources_changed(self) -> None:
        """Publish the free capacity again, for example after a job started. Any thread."""

        loop = self._loop
        if not self._running or loop is None or self.ledger is None:
            return
        try:
            loop.call_soon_threadsafe(self.peers.resources_changed)
        except RuntimeError:
            return  # the loop closed: the node stops

    def work_started(self, key: tuple[str, ...], demand: JobDemand) -> None:
        """Count work that is not a job until ``work_ended``. A worker counts it in the main process."""

        if self._relay is not None:
            self._relay("network.work_started", key, demand)
        elif self.ledger is not None:
            self.ledger.reserve(key, demand)
            self.resources_changed()

    def take_work(
        self, key: tuple[str, ...], demand: JobDemand, card_id: str | None
    ) -> CapacityGrant | CapacityRefusal:
        """Reserve ``demand`` until ``work_ended``, or refuse it. A worker asks the main process."""

        answer: CapacityGrant | CapacityRefusal
        if self._relay is not None:
            assert self._ask is not None
            answer = self._ask("network.work_taken", key, demand, card_id).result()
            return answer
        assert self.ledger is not None
        self.monitor.ensure_measured()
        answer = self.ledger.take(key, demand, card_id=card_id, tells_memory=True)
        if not answer and demand.gpu_memory_bytes and self.monitor.measure_again():
            answer = self.ledger.take(key, demand, card_id=card_id, tells_memory=True)
        if isinstance(answer, CapacityGrant):
            self.resources_changed()
        return answer

    def work_loaded(
        self, key: tuple[str, ...], memory_bytes: int | None, gpu_memory_bytes: int | None
    ) -> None:
        """The work of ``key`` uses its memory now; measure soon, so that it stops being pending."""

        for value in (memory_bytes, gpu_memory_bytes):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"loaded() takes a number of bytes from 0, not {value!r}")
        if self._relay is not None:
            self._relay("network.work_loaded", key, memory_bytes, gpu_memory_bytes)
        elif self.ledger is not None and self.ledger.loaded(
            key, memory_bytes=memory_bytes, gpu_memory_bytes=gpu_memory_bytes
        ):
            self.monitor.refresh()

    def work_ended(self, key: tuple[str, ...]) -> None:
        if self._relay is not None:
            self._relay("network.work_ended", key)
        elif self.ledger is not None and self.ledger.free(key):
            self.capacity_freed()

    def capacity_freed(self) -> None:
        """Publish the room of a reservation that ended, and offer the refused jobs again."""

        if self.ledger is not None and self.ledger.card_was_freed:
            self.monitor.refresh()
        self.resources_changed()
        self.admission_changed()

    def _recount_queued(self, new_work: bool) -> None:
        if self._running:
            self.peers.recount_queued(new_work=new_work)

    def refresh_revocations(self) -> None:
        """Read the revocation list into memory. It blocks on the database: call it in a thread.

        The network reads the list at start, on each heartbeat, after the replication applies a
        revocation, and when the CLI notifies the runtime service (``revocations_changed``).
        """

        while True:
            noted = self._revocations_noted
            rows = self._read_revocations()
            with self._revocation_lock:
                # A revocation that this process wrote during the read can be missing in the rows.
                if noted == self._revocations_noted:
                    self._revocation_rows = rows
                    break
        if self.certificate is not None and self.is_superseded(self.certificate):
            self.request_renewal()

    def request_renewal(self) -> None:
        """Ask the renewal loop to renew the certificate now, whatever its expiry."""

        self._renewal_requested = True

    def renewal_done(self) -> None:
        self._renewal_requested = False
        self._renewal_failure = None

    def report_renewal_failure(self, reason: str) -> None:
        """Log why the renewal failed; the renewal loop repeats it, the log does not."""

        if reason != self._renewal_failure:
            self._renewal_failure = reason
            logger.warning("certificate renewal failed: %s", reason)

    def report_ignored_names(self, node_id: str, grant: ResolvedGrant) -> None:
        """Log what a renewal of ``node_id`` ignores, once until that changes."""

        ignored = (grant.undeclared, tuple(grant.withheld))
        if self._ignored_names.get(node_id, ((), ())) == ignored:
            return
        self._ignored_names[node_id] = ignored
        if grant.undeclared:
            logger.warning(
                "the grant of node %s names %s, which this application does not declare; "
                "its certificate does not hold them",
                node_id,
                ", ".join(grant.undeclared),
            )
        for permission, missing in grant.withheld.items():
            logger.warning(
                "the certificate of node %s does not hold %s, which needs %s",
                node_id,
                permission,
                ", ".join(missing),
            )

    @property
    def renewal_requested(self) -> bool:
        return self._renewal_requested

    async def revocations_changed(self) -> None:
        """Read the revocation list again and close the sessions of revoked nodes."""

        await asyncio.to_thread(self.refresh_revocations)
        await self.peers.close_revoked()

    def note_revocation(self, row: Mapping[str, Any]) -> None:
        """Add a revocation that this process wrote to the list in memory."""

        with self._revocation_lock:
            self._revocations_noted += 1
            if self._revocation_rows is not None:
                self._revocation_rows = (*self._revocation_rows, dict(row))

    def _revocation_list(self) -> tuple[Mapping[str, Any], ...]:
        rows = self._revocation_rows
        # Outside a running network (the CLI, offline tooling), the database is the only list.
        return rows if rows is not None else self._read_revocations()

    def revocations(self) -> tuple[frozenset[str], Mapping[str, float]]:
        """The revoked nodes, and for each node the cut-off before which its certificates end."""

        rows = self._revocation_list()
        nodes = frozenset(row["node_id"] for row in rows if row["issued_before"] is None)
        cutoffs: dict[str, float] = {}
        for row in rows:
            cutoff = row["issued_before"]
            if cutoff is not None:
                cutoffs[row["node_id"]] = max(cutoffs.get(row["node_id"], cutoff), cutoff)
        return nodes, cutoffs

    def is_superseded(self, certificate: Certificate) -> bool:
        """Whether the admin changed the roles of the node after it issued ``certificate``."""

        cutoff = self.revocations()[1].get(certificate.node)
        return cutoff is not None and certificate.issued_at < cutoff

    def revocation_of(self, node_id: str) -> Mapping[str, Any] | None:
        """The revocation row of ``node_id``, oldest first."""

        for row in sorted(self._revocation_list(), key=lambda item: item["revoked_at"]):
            if row["node_id"] == node_id and row["issued_before"] is None:
                return dict(row)
        return None

    def verify(self, certificate: Certificate, *, allow_superseded: bool = False) -> None:
        """Verify a certificate against the local network, clock, and revocations.

        A superseded certificate raises ``CertificateSupersededError`` unless ``allow_superseded``.
        """

        assert self.network_id is not None
        nodes, cutoffs = self.revocations()
        try:
            verify_certificate(
                certificate,
                network=self.network_id,
                now=self.now(),
                max_clock_drift_seconds=self.config.max_clock_drift_seconds,
                revoked_nodes=nodes,
                superseded_before={} if allow_superseded else cutoffs,
            )
        except PeerRevokedError as error:
            raise self.revoked_error(certificate.node) from error

    def revoked_error(self, node_id: str) -> PeerRevokedError:
        """The refusal of a revoked node; its message names the revocation."""

        return PeerRevokedError(_revocation_text(node_id, self.revocation_of(node_id)))

    def record_revocation_refusal(self, peer: str, message: str) -> None:
        """Remember that ``peer`` refused this node because the admin revoked it."""

        if self._revocation_refusal is not None:
            return
        logger.warning("peer %s refused this node: %s", peer, message)
        # ``revoked_at`` is the time of the first refusal; the peer message names the revocation.
        self._revocation_refusal = MembershipState(
            state="revoked", reason=message, revoked_at=self.now(), refused_by=peer
        )

    def membership_state(self) -> MembershipState:
        """This node's standing: its own revocation list first, then refusals from peers."""

        row = self.revocation_of(self.node_id)
        if row is not None:
            return MembershipState(
                state="revoked",
                reason=f"{_revocation_text(self.node_id, row)} (from the revocation list)",
                revoked_at=float(row["revoked_at"]),
            )
        if self._revocation_refusal is not None:
            return self._revocation_refusal
        return MembershipState(state="member")

    def holds_membership(self) -> bool:
        """Whether the key directory holds any membership file: a join or ``network init`` wrote it."""

        return any(
            (self.key_dir / name).exists()
            for name in (NETWORK_PUBLIC_FILE, CERTIFICATE_FILE, ADMIN_ID_FILE)
        )

    def load_membership(self) -> None:
        """Read and verify the membership files of this node.

        It raises ``MembershipError`` or ``ProtocolError`` with the reason when a file is missing,
        damaged, or not private, or when the certificate is of another version, node, or network,
        expired, issued in the future, or revoked. A superseded certificate loads: the member
        renews it with the admin. It reads the database when no revocation list is in memory.
        """

        self.network_id = read_private_text(self.key_dir / NETWORK_PUBLIC_FILE).strip()
        self.certificate = Certificate.from_json(read_private_text(self.key_dir / CERTIFICATE_FILE))
        self._admin_id = None
        _ = self.admin_id
        if self.certificate.node != self.node_id:
            raise MembershipError("certificate belongs to another node")
        self.verify(self.certificate, allow_superseded=True)

    def forget_membership(self) -> None:
        """Drop what this process holds in memory of a network that the node left."""

        self.network_id = None
        self.certificate = None
        self._admin_id = None
        self._revocation_refusal = None
        self._revocation_rows = None
        self._ignored_names.clear()
        self.renewal_done()

    def membership_problem(self) -> str | None:
        """Load the membership files; return why they cannot be used, or None when they load.

        After a problem, this node holds no network ID, certificate, or admin ID in memory.
        """

        try:
            self.load_membership()
        except (MembershipError, ProtocolError) as error:
            self.network_id = None
            self.certificate = None
            self._admin_id = None
            return str(error)
        return None

    def _start_monitor(self, *, announce: bool) -> None:
        self.monitor = CapacityMonitor(self, self.ledger, announce=announce)
        self._tasks.append(asyncio.create_task(self.monitor.run()))

    async def _stop_tasks(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def _start_standby(
        self, state: Literal["not_joined", "membership_invalid"], reason: str | None
    ) -> None:
        """Record that this process runs the node without the network, and publish it once.

        The blob store opens: a node keeps and reads its own blobs without a network.
        """

        self._loop = asyncio.get_running_loop()
        self.blobs.start()
        if self.ledger is not None:
            # Local work reserves capacity without a network too; no peer hears of it.
            self._start_monitor(announce=False)
        self._standby = state
        self.membership_reason = reason
        if reason is None:
            logger.info(
                "node %s has not joined a network; run stackemic network join, then restart",
                self.node_id,
            )
        else:
            logger.warning(
                "node %s starts without the node network. %s", self.node_id, self.invalid_text()
            )
        self.app.live.publish(
            "network.nodes",
            key=self.node_id,
            data={
                "state": "self",
                "version": None,
                "application_version": self.versions.application,
                "release": None,
                "network_state": state,
                "reason": reason,
            },
        )

    async def start(self) -> None:
        """Start the node network, or start the node without it when it has no usable membership.

        The node reads only its own files and database here; no peer takes part. Without any
        membership file the state is ``not_joined``. With membership files that cannot be used
        (see ``load_membership``) the state is ``membership_invalid`` and ``membership_reason``
        holds the error. In both states the node binds no peer endpoint and runs no network
        service or loop, the application serves its local routes and its own blobs, and calls
        that need membership fail with the reason until a join (or ``network init`` on the admin)
        and the next start.

        Only errors that are not about membership fail the start: a database error, for example
        while the revocation list is read. The node key is read when the application is built, so
        an unreadable node key fails before this call.
        """

        if not self.holds_membership():
            self._start_standby("not_joined", None)
            return
        # Membership and the revocation list come from files and the database: read them off
        # the event loop, before any peer can reach this node.
        await asyncio.to_thread(self.refresh_revocations)
        problem = await asyncio.to_thread(self.membership_problem)
        if problem is not None:
            self._start_standby("membership_invalid", problem)
            return
        self._loop = asyncio.get_running_loop()
        self.blobs.start()
        self._exposed = build_exposed(self.app, self.config.expose)
        self.streams.start()
        self.registry.register("network.call", self._on_call)
        self.replication.register(self.registry)
        self.blobs.register(self.registry)
        self.registry.register("jobs.offer", self._on_jobs_offer)
        self.registry.register("jobs.claim", self._on_jobs_claim)
        self.registry.register("jobs.renew", self._on_jobs_renew)
        self.registry.register("jobs.report", self._on_jobs_report)
        self.registry.register("jobs.status", self._on_jobs_status)
        self.registry.register("jobs.cancel", self._on_jobs_cancel)
        membership.register_admin_operations(self)
        leases.register_authority(self)
        await self.peers.start()
        if self.ledger is not None or self.config.advertise:
            self._start_monitor(announce=True)
        self._tasks.append(asyncio.create_task(self._renewal_loop()))
        self._tasks.append(asyncio.create_task(self._expiry_loop()))
        if self.config.blob_store_max_bytes is not None:
            self._tasks.append(asyncio.create_task(self._blob_gc_loop()))
        if getattr(self.app, "jobs", None) is not None:
            self._tasks.append(asyncio.create_task(self.dispatch_client.report_loop()))
        if self.replication_plan is not None:
            # Before the first pull: the rows this node wrote under an earlier plan go out again,
            # and so do the owned rows whose committed state has no change record.
            await asyncio.to_thread(resend_stale_rows, self)
            try:
                await asyncio.to_thread(record_unlogged_rows, self)
            except Exception:
                # The compaction round runs the audit again; the start goes on.
                logger.exception("replication audit failed")
            self._tasks.append(asyncio.create_task(self.replication.applier.run()))
            self._tasks.append(asyncio.create_task(self.replication.sync_loop()))
            self._tasks.append(asyncio.create_task(self.replication.compaction_loop()))
            self._tasks.append(asyncio.create_task(self.files_sync.run()))
            if self.vector_replica is not None:
                self._tasks.append(asyncio.create_task(self.vector_replica.run()))
        self._running = True

    def _runner_queues(
        self, session: Any, body: dict[str, Any]
    ) -> tuple[Any, list[str], frozenset[str], frozenset[str]]:
        certificate = session.certificate
        if certificate is None or not set(self.config.claim_permissions) & set(
            certificate.permissions
        ):
            raise PeerUnauthorizedError("only a node with a claim permission may claim jobs")
        if session.application != self.application:
            raise PeerUnauthorizedError("node belongs to another application")
        queues = body.get("queues")
        if not isinstance(queues, list) or not all(isinstance(item, str) for item in queues):
            raise ProtocolError("queues must be a list of names")
        pinned = f"node:{session.node_id}"
        allowed = [
            queue
            for queue in queues
            if queue == pinned or (not queue.startswith("node:") and QUEUE_PATTERN.fullmatch(queue))
        ]
        try:
            labels = frozenset(validate_labels(body.get("labels", []), "labels"))
        except NetworkConfigError as error:
            raise ProtocolError(str(error)) from error
        operations = body.get("operations")
        if (
            not isinstance(operations, list)
            or len(operations) > MAX_RUNNER_OPERATIONS
            or not all(isinstance(item, str) and 0 < len(item) <= 1024 for item in operations)
        ):
            raise ProtocolError(f"operations must be at most {MAX_RUNNER_OPERATIONS} operation IDs")
        return certificate, allowed, labels, frozenset(operations)

    async def _on_jobs_offer(self, session: Any, body: dict[str, Any]) -> dict[str, Any]:
        certificate, queues, labels, operations = self._runner_queues(session, body)
        skip = body.get("skip", [])
        if (
            not isinstance(skip, list)
            or len(skip) > MAX_OFFER_SKIP
            or not all(
                isinstance(item, list)
                and len(item) == 2
                and isinstance(item[0], str)
                and len(item[0]) <= 36
                and _is_revision(item[1])
                for item in skip
            )
        ):
            raise ProtocolError(
                f"skip must be at most {MAX_OFFER_SKIP} pairs of dispatch ID and revision"
            )
        offers = await anyio.to_thread.run_sync(
            lambda: self.dispatch.offers(
                queues=queues,
                labels=labels,
                operations=operations,
                skip=[(item[0], item[1]) for item in skip],
                tenant=certificate.tenant,
            )
        )
        return {"offers": offers}

    async def _on_jobs_claim(self, session: Any, body: dict[str, Any]) -> dict[str, Any]:
        certificate, queues, labels, operations = self._runner_queues(session, body)
        dispatch_id = body.get("dispatch_id")
        if not isinstance(dispatch_id, str) or len(dispatch_id) > 36:
            raise ProtocolError("dispatch_id must be a dispatch ID")
        revision = body.get("revision")
        if not _is_revision(revision):
            raise ProtocolError("revision must be the revision of the offer")
        now = self.now()
        claimed = await anyio.to_thread.run_sync(
            lambda: self.dispatch.claim(
                caller=session.node_id,
                dispatch_id=dispatch_id,
                revision=revision,
                queues=queues,
                labels=labels,
                operations=operations,
                tenant=certificate.tenant,
                now=now,
            )
        )
        if claimed is None:
            return {"job": None}
        return {"job": {**claimed, "payload": json.loads(claimed["payload"])}}

    async def _on_jobs_renew(self, session: Any, body: dict[str, Any]) -> dict[str, Any]:
        items = body.get("items")
        if not isinstance(items, list) or len(items) > MAX_RENEW_ITEMS:
            raise ProtocolError(f"items must be at most {MAX_RENEW_ITEMS} pairs")
        try:
            pairs = [(str(item[0]), int(item[1])) for item in items]  # type: ignore[union-attr]
        except (TypeError, ValueError, IndexError) as error:
            raise ProtocolError("items must be [dispatch_id, generation] pairs") from error
        now = self.now()
        renewed: dict[str, Any] = await anyio.to_thread.run_sync(
            lambda: self.dispatch.renew(caller=session.node_id, items=pairs, now=now)
        )
        return renewed

    async def _on_jobs_report(self, session: Any, body: dict[str, Any]) -> dict[str, Any]:
        for name in ("error_type", "error_message"):
            if body.get(name) is not None and not isinstance(body[name], str):
                raise ProtocolError(f"job report {name} must be a string")
        result = body.get("result")
        if result is not None:
            try:
                valid = isinstance(result, str) and isinstance(json.loads(result), dict)
            except ValueError:
                valid = False
            if not valid:
                raise ProtocolError("job report result must be a JSON object")
        try:
            dispatch_id, generation, state = (
                str(body["dispatch_id"]),
                int(body["generation"]),
                str(body["state"]),
            )
        except (KeyError, TypeError, ValueError) as error:
            raise ProtocolError("job report is malformed") from error
        now = self.now()
        try:
            accepted = await anyio.to_thread.run_sync(
                lambda: self.dispatch.report(
                    caller=session.node_id,
                    dispatch_id=dispatch_id,
                    generation=generation,
                    state=state,
                    error_type=body.get("error_type"),
                    error_message=body.get("error_message"),
                    result=result,
                    now=now,
                )
            )
        except (TypeError, ValueError) as error:
            raise ProtocolError("job report is malformed") from error
        return {"accepted": accepted}

    def _routed_job(self, session: Any, body: dict[str, Any]) -> str:
        if session.application != self.application:
            raise PeerUnauthorizedError("node belongs to another application")
        dispatch_id = body.get("dispatch_id")
        if not isinstance(dispatch_id, str) or not 0 < len(dispatch_id) <= 36:
            raise ProtocolError("dispatch_id must be a dispatch ID")
        return dispatch_id

    def _visible(
        self, session: Any, status: JobStatus | None, tenant: str | None
    ) -> dict[str, Any]:
        own = session.certificate.tenant if session.certificate is not None else None
        if status is None or (own is not None and tenant != own):
            return {"status": None}
        return {
            "status": job_status_to_wire(
                replace(status, idempotency_key=public_job_key(status.idempotency_key))
            )
        }

    async def _on_jobs_status(self, session: Any, body: dict[str, Any]) -> dict[str, Any]:
        dispatch_id = self._routed_job(session, body)

        def read() -> tuple[JobStatus | None, str | None]:
            return self.dispatch.get(dispatch_id), self.dispatch.tenant_of(dispatch_id)

        status, tenant = await anyio.to_thread.run_sync(read)
        return self._visible(session, status, tenant)

    async def _on_jobs_cancel(self, session: Any, body: dict[str, Any]) -> dict[str, Any]:
        dispatch_id = self._routed_job(session, body)
        if session.certificate is None or not set(self.config.job_permissions) & set(
            session.certificate.permissions
        ):
            raise PeerUnauthorizedError("only a job permission may cancel routed jobs")
        reason = body.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise ProtocolError("reason must be a string")
        own = session.certificate.tenant if session.certificate is not None else None

        def cancel() -> tuple[JobStatus | None, str | None]:
            tenant = self.dispatch.tenant_of(dispatch_id)
            if own is not None and tenant != own:
                return None, tenant
            return self.dispatch.cancel(dispatch_id, reason=reason, now=self.now()), tenant

        status, tenant = await anyio.to_thread.run_sync(cancel)
        return self._visible(session, status, tenant)

    async def routed_job(
        self, operation: str, job_id: str, origin: str, reason: str | None
    ) -> JobStatus | None:
        """Read or cancel a routed job on its ``origin``, which holds its authoritative status."""

        if not valid_node_id(origin):
            raise ValueError("origin must be a node ID")
        if origin == self.node_id:

            def local() -> JobStatus | None:
                if operation == "jobs.status":
                    status = self.dispatch.get(job_id)
                else:
                    status = self.dispatch.cancel(job_id, reason=reason, now=self.now())
                if status is None:
                    return None
                return replace(status, idempotency_key=public_job_key(status.idempotency_key))

            found: JobStatus | None = await anyio.to_thread.run_sync(local)
            return found
        session = await self.peers.connect(origin)
        body: dict[str, Any] = {"dispatch_id": job_id}
        if operation == "jobs.cancel":
            body["reason"] = reason
        answer = await request(
            session.connection,
            operation,
            body,
            max_bytes=self.config.max_message_bytes,
            timeout=self.config.rpc_timeout_seconds,
        )
        wire = answer.get("status")
        return None if wire is None else job_status_from_wire(wire)

    async def _expiry_loop(self) -> None:
        while True:
            await asyncio.sleep(self.config.heartbeat_interval_seconds)
            try:
                await asyncio.to_thread(self.dispatch.expire, now=self.now())
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("dispatch expiry tick failed")

    async def _blob_gc_loop(self) -> None:
        max_bytes = self.config.blob_store_max_bytes
        assert max_bytes is not None
        while True:
            await asyncio.sleep(self.config.blob_gc_interval_seconds)
            try:
                await self.blobs.collect_garbage(max_bytes)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("blob garbage collection failed")

    async def _on_call(self, session: Any, body: dict[str, Any]) -> dict[str, Any]:
        return await execute_peer_call(self.app, self._exposed, session, body)

    def _forwarded_headers(self) -> dict[str, str]:
        """The headers of the current request that peer calls carry."""

        context = get_current_endpoint_context()
        request_object = context.request if context is not None else None
        headers = getattr(
            getattr(request_object, "transport_request", request_object), "headers", None
        )
        if not headers:
            return {}
        allowed = self.app._plugin_manager.forwarded_headers()
        return {
            str(name).lower(): str(value)
            for name, value in headers.items()
            if str(name).lower() in allowed
        }

    def route_for(self, endpoint: Callable[..., Any]) -> Any:
        """The mounted route of an endpoint method such as ``Runner.status``."""

        route = self.app._managed_execution.route_for_callable(endpoint)
        if route is None:
            raise ValueError(f"{endpoint_label(endpoint)} is not a mounted endpoint")
        return route

    async def call_route(self, node_id: str, route: Any, payload: Mapping[str, Any]) -> Any:
        """Call a plain endpoint exposed by another node and return its data."""

        if route_kind(route) != "call":
            raise ValueError(f"{route.id} is a stream route; use open_stream")
        if node_id == self.node_id:
            raise ValueError("node_id is this node; run the endpoint locally")
        session = await self.peers.connect(node_id)
        body: dict[str, Any] = {"route": route.id, "payload": dict(payload)}
        headers = self._forwarded_headers()
        if headers:
            body["headers"] = headers
        try:
            answer = await request(
                session.connection,
                "network.call",
                body,
                max_bytes=self.config.max_message_bytes,
                timeout=self.config.rpc_timeout_seconds,
            )
        except PeerCallError as error:
            raise self.peers.explain_refusal(node_id, error) from error
        return answer.get("data")

    async def call_owner(
        self, model: type, row_id: str, route: Any, payload: Mapping[str, Any]
    ) -> Any:
        """Run a plain endpoint on the node that owns a row, here or on the owner."""

        if route_kind(route) != "call":
            raise ValueError(f"{route.id} is a stream route; call_owner runs plain routes only")
        owner = await asyncio.to_thread(self.owner_of, model, row_id)
        if owner != self.node_id:
            return await self.call_route(owner, route, payload)
        if self.certificate is None:
            raise NetworkError("this node has no certificate yet")
        # The owner depends on the data, so the local branch refuses what a peer call refuses.
        refuse_as_peer(self._exposed, route.id)
        answer = await run_peer_route(
            self.app,
            route,
            self.certificate,
            dict(payload),
            tenant=self.certificate.tenant,
            headers=self._forwarded_headers(),
        )
        return answer["data"]

    def owner_of(self, model: type, row_id: str) -> str:
        """Return the node that owns a row of a table replicated with the ``owner`` policy."""

        return owner_of(self, model, row_id)

    async def open_route(self, node_id: str, route: Any, payload: Mapping[str, Any]) -> PeerChannel:
        """Open a stream to a streaming or WebSocket endpoint exposed by another node."""

        return await open_route_stream(self, node_id, route, payload)

    async def forward(
        self,
        node_id: str,
        service: str,
        *,
        port: int = 0,
        unix_path: Path | None = None,
        allow_local_users: bool = False,
    ) -> PeerForward:
        """Listen on a local port or socket and tunnel each connection to a service of a node."""

        if node_id == self.node_id:
            raise ValueError("node_id is this node; run the endpoint locally")
        validate_queue_name(service)
        await self.peers.connect(node_id)  # fail now when the node is not reachable
        forward = PeerForward(self, node_id, service)
        await forward.start(port=port, unix_path=unix_path, allow_local_users=allow_local_users)
        self.forwards.add(forward)
        return forward

    async def stop(self) -> None:
        if self._standby is not None:
            self._standby = None
            self.membership_reason = None
            self._loop = None
            await self._stop_tasks()
            return
        self._running = False
        await self._stop_tasks()
        await self.replication.close()
        self.dispatch_client.release_all()
        for forward in tuple(self.forwards):
            await forward.close()
        for channel in tuple(self.channels):
            await channel.abort(CLOSE_GOING_AWAY)
        await self.peers.stop()
        self._loop = None
        self._revocation_rows = None

    async def _renewal_loop(self) -> None:
        while True:
            await asyncio.sleep(self.config.heartbeat_interval_seconds)
            try:
                await membership.renew_if_due(self)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("certificate renewal tick failed")


__all__ = ["NetworkRuntime"]
