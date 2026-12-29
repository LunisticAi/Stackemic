from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Mapping

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from stackemic.mesh import (
    AdvertisementTooLargeError,
    Certificate,
    CertificateSupersededError,
    LightSessionView,
    MembershipError,
    NetworkConfigError,
    NetworkError,
    NodeView,
    PeerAddress,
    PeerCallError,
    PeerConnection,
    PeerEndpoint,
    PeerRevokedError,
    PeerUnauthorizedError,
    PeerUnavailableError,
    ProtocolError,
    protocol,
)
from stackemic.mesh.admission import validate_labels
from stackemic.mesh.certificates import canonical_bytes, verify_certificate_signature
from stackemic.mesh.config import (
    ReleaseRelation,
    ReplicationEvent,
    ReplicationEventKind,
    validate_queue_name,
)
from stackemic.mesh.framing import (
    CLOSE_EXPIRED,
    CLOSE_GOING_AWAY,
    CLOSE_IDLE,
    CLOSE_NORMAL,
    CLOSE_POLICY,
    CLOSE_PROTOCOL,
    CLOSE_REVOKED,
    CLOSE_SUPERSEDED,
    CLOSE_TRY_AGAIN,
)
from stackemic.mesh.identity import valid_node_id
from stackemic.mesh.protocol import JOIN_ALPN, PEER_ALPN
from stackemic.mesh.resources import NodeResources
from stackemic.mesh.schema import NETWORK_CERTIFICATES_TABLE, NETWORK_NODES_TABLE

from . import membership
from .members import (
    GOSSIP_HOPS,
    MAX_GOSSIP_RECORDS,
    MemberRecord,
    record_from_wire,
    record_to_wire,
    sign_beat,
    sign_record,
    verify_beat,
    verify_record,
)
from .replication.quarantine import wake_origin
from .rpc import OperationRegistry, PeerSession, request, serve_connection
from .versions import release_relation

if TYPE_CHECKING:
    from .runtime import NetworkRuntime

logger = logging.getLogger("stackemic.network")

# The replication event that a peer release raises, when it raises one.
_RELEASE_EVENTS: dict[ReleaseRelation, ReplicationEventKind] = {
    "newer": "upgrade_required",
    "older": "peer_outdated",
    "collision": "release_collision",
}


@dataclass
class NodeInfo:
    node_id: str
    learned_at: float
    application: str | None = None
    permissions: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    address: PeerAddress | None = None
    last_seen_at: float | None = None
    path: str | None = None
    rtt_ms: int | None = None
    advertised: dict[str, Any] = field(default_factory=dict)
    failures: int = 0
    next_dial_at: float = 0.0
    protocols: tuple[int, ...] = ()
    protocol: int | None = None
    stackemic_version: str | None = None
    application_version: str | None = None
    replication_digest: str | None = None
    incompatible: bool = False
    warned: tuple[str | None, str | None, str | None] | None = None
    beat: int = 0
    # The beat, the record version that the beat signature covers, and the signature itself.
    beat_version: int = 0
    beat_signature: str | None = None
    beat_changed_at: float | None = None
    record: MemberRecord | None = None
    busy_until: float = 0.0
    queues: tuple[str, ...] = ()
    resources: NodeResources = field(default_factory=NodeResources)


# A heartbeat comes from a member, but a member must not be able to fill the address book or
# memory: at most ``MAX_GOSSIP_RECORDS`` records are read from one heartbeat, the beats of at
# most ``MAX_BOOK_NODES`` nodes, the address book learns no new node beyond its cap, and a larger
# ``advertised`` map is dropped.
MAX_BOOK_NODES = 1024
# A node that answered a view dial with ``call`` is full: do not choose it as a view target.
VIEW_BUSY_SECONDS = 120.0
VIEW_ROTATION_SECONDS = 60.0
# Last-seen times of peers are written at most this often: a commit per heartbeat does not scale.
PERSIST_SECONDS = 5.0
MAX_ADVERTISED_BYTES = 16 * 1024
# A new member record goes to the view sessions at once, and at most this often.
RECORD_PUSH_MIN_INTERVAL_SECONDS = 0.25
# Connections that have not completed their hello (or a join) are not authenticated: anyone who
# knows the node ID can open one. Beyond this many at once, a new one is closed at once.
MAX_PENDING_CONNECTIONS = 64
# One remote node ID may hold at most this many pending connections at once.
MAX_PENDING_PER_NODE = 2
# A beat signature is a base64 Ed25519 signature: 88 characters. The limit leaves room for more.
MAX_BEAT_SIGNATURE_CHARS = 128


def _address_of(raw: Any) -> PeerAddress | None:
    if not isinstance(raw, Mapping):
        return None
    try:
        return PeerAddress.from_dict(raw)
    except NetworkError:
        return None


@dataclass(frozen=True)
class Hello:
    certificate: Certificate
    application: str
    address: PeerAddress
    labels: tuple[str, ...]
    protocols: tuple[int, ...]
    stackemic_version: str | None
    application_version: str | None
    replication_digest: str | None
    purpose: str
    member: str


def _version_text(body: Mapping[str, Any], key: str, limit: int) -> str | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not 0 < len(value) <= limit:
        raise MembershipError(f"hello {key} is malformed")
    return value


def _protocols_of(body: Mapping[str, Any]) -> tuple[int, ...]:
    # A hello without ``protocols`` comes from a node that negotiates no protocol: it speaks
    # none of ours and is recorded as incompatible.
    if "protocols" not in body:
        return ()
    value = body["protocols"]
    if (
        not isinstance(value, list)
        or not 0 < len(value) <= protocol.MAX_PROTOCOLS
        or not all(type(item) is int and 0 < item < 65536 for item in value)
    ):
        raise MembershipError("hello protocols are malformed")
    return tuple(sorted(set(value)))


def _labels_of(body: Mapping[str, Any]) -> tuple[str, ...]:
    try:
        return validate_labels(body.get("labels", []), "labels")
    except NetworkConfigError:
        return ()


def _queues_of(body: Mapping[str, Any]) -> tuple[str, ...]:
    queues = body.get("queues", [])
    try:
        if not isinstance(queues, list):
            return ()
        return tuple(validate_queue_name(queue) for queue in queues)
    except NetworkConfigError:
        return ()


def _dialable(address: PeerAddress) -> bool:
    return bool(address.relay_url or address.direct_addresses)


DUPLICATE_CLOSE_GRACE_SECONDS = 5.0
"""How long a duplicate connection keeps serving before this node closes it."""


class PeerManager:
    """Endpoint, accept and dial loops, hello, heartbeats, address book, and node views."""

    def __init__(self, runtime: "NetworkRuntime", registry: OperationRegistry) -> None:
        self.runtime = runtime
        self.registry = registry
        self.endpoint: PeerEndpoint | None = None
        self._book: dict[str, NodeInfo] = {}
        self._sessions: dict[str, PeerSession] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._connection_tasks: set[asyncio.Task[Any]] = set()
        self._dirty: set[str] = set()
        self._persisted_at = 0.0
        self._dialing: set[str] = set()
        self._connecting: dict[str, asyncio.Future[PeerSession]] = {}
        # The active view: ``_near`` holds the nearest half of the targets, ``_far`` the random half.
        self._near: set[str] = set()
        self._far: set[str] = set()
        self._rotated_at = 0.0
        self._promoting: set[str] = set()
        self._beating: set[str] = set()
        self._published: dict[str, tuple[Any, ...]] = {}
        self._nodes_scheduled = False
        self._push_handle: asyncio.TimerHandle | None = None
        self._revocation_read: asyncio.Task[None] | None = None
        self._pushed_at = 0.0
        self._repush: set[str] = set()
        # The beat starts from the clock, so a restarted node never beats lower than the value
        # its peers hold. A beat of another node advances the stored beat only when its signature
        # verifies (``_absorb``), so a member cannot move the beat of a node it does not control.
        self._beat = int(time.time() * 1000)
        self._beat_key: tuple[int, int] | None = None
        self._beat_signature: str | None = None
        self._own: MemberRecord | None = None
        self._queued: dict[str, int] = {}
        # A job became claimable since the last own record: the next one gets a new version.
        self._new_work = False
        self._recount_wanted = False
        self._recount_task: asyncio.Task[None] | None = None
        self._advertised_values: dict[str, Any] = {}
        # Per peer: node ID -> the record version that peer is known to hold.
        self._sent: dict[str, dict[str, int]] = {}
        # Incoming sessions that have not completed their hello, by ``id`` (sessions are mutable).
        self._pending: dict[int, PeerSession] = {}
        # What the event loop learned and the database does not hold yet. The store task writes
        # it in a worker thread, so a full connection pool never blocks the loop.
        self._unsaved_nodes: set[str] = set()
        self._unsaved_certificates: dict[str, Certificate] = {}
        self._unsaved_self: dict[str, Any] | None = None
        self._store_wake: asyncio.Event | None = None
        registry.register("network.hello", self._on_hello, before_hello=True)
        registry.register("network.heartbeat", self._on_heartbeat)
        registry.register("network.view", self._on_view)
        registry.register("network.members", self._on_members)

    # ---- address book -------------------------------------------------

    def _on_network_loop(self) -> bool:
        """Whether this call runs on the event loop of the running node network."""

        loop = self.runtime._loop
        if loop is None:
            return False
        try:
            return asyncio.get_running_loop() is loop
        except RuntimeError:
            return False

    def _read_book(self) -> list[Mapping[str, Any]]:
        with self.runtime.session() as session:
            return list(session.execute(select(NETWORK_NODES_TABLE)).mappings().all())

    def load_book(self) -> None:
        """Read the address book from the database. It blocks: the network start reads the rows in
        a thread and fills the book on the loop (``_fill_book``)."""

        self._fill_book(self._read_book())

    def _fill_book(self, rows: list[Mapping[str, Any]]) -> None:
        now = self.runtime.now()
        for row in rows:
            if row["node_id"] == self.runtime.node_id:
                continue
            try:
                address = PeerAddress.from_dict(json.loads(row["address"]))
            except (ValueError, NetworkError):
                continue
            self._book[row["node_id"]] = NodeInfo(
                node_id=row["node_id"],
                learned_at=now,
                application=row["application"],
                permissions=tuple(json.loads(row["permissions"] or "[]")),
                address=address,
                last_seen_at=row["last_seen_at"],
                path=row["path"],
                rtt_ms=row["rtt_ms"],
                protocols=tuple(json.loads(row["protocols"] or "[]")),
                stackemic_version=row["stackemic_version"],
                application_version=row["application_version"],
                replication_digest=row["replication_digest"],
            )

    def record_self(self, address: PeerAddress, certificate: Certificate) -> None:
        """Persist the local node's own address-book row (``network init`` and every start)."""

        now = self.runtime.now()
        values = {
            "node_id": self.runtime.node_id,
            "application": self.runtime.application,
            "permissions": json.dumps(list(certificate.permissions)),
            "address": json.dumps(address.to_dict()),
            "protocols": json.dumps(list(self.runtime.protocols)),
            "stackemic_version": self.runtime.versions.stackemic,
            "application_version": self.runtime.versions.application,
            "replication_digest": self._own_digest(),
            "updated_at": now,
        }
        if self._on_network_loop():
            self._unsaved_self = values
            self._keep_certificate(certificate)
            self._wake_store()
            return
        self._write_store([], [certificate], values)

    def learn(
        self,
        address: PeerAddress,
        *,
        application: str | None = None,
        permissions: tuple[str, ...] = (),
        labels: tuple[str, ...] | None = None,
    ) -> NodeInfo:
        """Add or update an address-book entry and persist it."""

        node_id = address.node_id
        if node_id == self.runtime.node_id:
            raise ValueError("a node does not learn itself")
        info = self._book.get(node_id)
        if info is None:
            info = NodeInfo(node_id=node_id, learned_at=self.runtime.now())
            self._book[node_id] = info
        # A bare address (no relay, no direct addresses) never replaces a dialable one.
        if info.address is None or address.relay_url or address.direct_addresses:
            info.address = address
        if application is not None:
            info.application = application
        if permissions:
            info.permissions = tuple(permissions)
        if labels is not None:
            info.labels = labels
        self._persist([node_id])
        return info

    def learn_certificates(self, session: Any, certificates: Mapping[str, Any]) -> None:
        """Store the membership certificates that a pull answer carries.

        ``certificates`` maps an origin node to certificate JSON. A certificate is kept only when
        the network signature is valid for this network and it names the origin it is listed
        under. Expiry and revocation are not checked: the origin may have written its changes
        while it was a member, and apply does not read revocations (see ``apply``). A learned
        certificate only proves who wrote a change. It creates no address-book row, because the
        node has no address for it.
        """

        network = self.runtime.network_id
        # Each answer lists its origins again: a certificate held with the same text is skipped
        # before any parsing, signature check, or write.
        origins = [origin for origin in certificates if isinstance(origin, str)]
        held = dict(
            session.execute(
                select(
                    NETWORK_CERTIFICATES_TABLE.c.node_id, NETWORK_CERTIFICATES_TABLE.c.certificate
                ).where(NETWORK_CERTIFICATES_TABLE.c.node_id.in_(origins))
            ).all()
        )
        valid: list[Certificate] = []
        for origin, text in certificates.items():
            if origin == self.runtime.node_id or not isinstance(text, str):
                continue
            if held.get(origin) == text:
                continue
            try:
                certificate = Certificate.from_json(text)
                verify_certificate_signature(certificate, network=str(network))
            except (ProtocolError, MembershipError):
                continue
            if certificate.node == origin:
                valid.append(certificate)
        for certificate in valid:
            self.store_certificate(session, certificate)

    def store_certificate(self, session: Any, certificate: Certificate) -> None:
        """Keep ``certificate`` for its node unless a stored one was issued at the same time or later.

        The rule is the same for a hello, a join, and a pull answer. The changes of that node that
        wait for a certificate become due at once.
        """

        node = certificate.node
        stored = session.execute(
            select(NETWORK_CERTIFICATES_TABLE.c.certificate).where(
                NETWORK_CERTIFICATES_TABLE.c.node_id == node
            )
        ).scalar_one_or_none()
        if stored is not None:
            try:
                current = Certificate.from_json(stored)
                verify_certificate_signature(current, network=str(self.runtime.network_id))
                if current.node == node and current.issued_at >= certificate.issued_at:
                    return
            except (ProtocolError, MembershipError):
                pass
        now = time.time()
        session.execute(
            sqlite_insert(NETWORK_CERTIFICATES_TABLE)
            .values(node_id=node, certificate=certificate.to_json(), updated_at=now)
            .on_conflict_do_update(
                index_elements=["node_id"],
                set_={"certificate": certificate.to_json(), "updated_at": now},
            )
        )
        wake_origin(session, node, now)

    def member_rows(self) -> list[dict[str, Any]]:
        """The dialable members, as sent to a node that joins. Revoked nodes and bare certificates are left out."""

        revoked, _ = self.runtime.revocations()
        own = self.local_address().to_dict()
        with self.runtime.session() as session:
            rows = session.execute(select(NETWORK_NODES_TABLE)).mappings().all()
        return [
            {
                "node_id": row["node_id"],
                "address": own
                if row["node_id"] == self.runtime.node_id
                else json.loads(row["address"]),
                "application": row["application"],
            }
            for row in rows
            if row["node_id"] not in revoked
        ]

    def local_address(self) -> PeerAddress:
        if self.endpoint is not None:
            return self.endpoint.address()
        address_for = getattr(self.runtime.config.transport, "address_for", None)
        address = address_for(self.runtime.node_id) if callable(address_for) else None
        if isinstance(address, PeerAddress):
            return address
        return PeerAddress(self.runtime.node_id, None, ())

    def _persist(self, node_ids: list[str] | set[str]) -> None:
        """Write the address-book rows of ``node_ids``; on the loop, the store task writes them."""

        if self._on_network_loop():
            self._unsaved_nodes.update(node_ids)
            self._wake_store()
            return
        self._write_store(self._node_rows(node_ids), [], None)

    def _save_certificate(self, certificate: Certificate) -> None:
        """Store a peer certificate; on the loop, the store task stores it."""

        if self._on_network_loop():
            self._keep_certificate(certificate)
            self._wake_store()
            return
        self._write_store([], [certificate], None)

    def _wake_store(self) -> None:
        if self._store_wake is not None:
            self._store_wake.set()

    def _keep_certificate(self, certificate: Certificate) -> None:
        held = self._unsaved_certificates.get(certificate.node)
        if held is None or certificate.issued_at > held.issued_at:
            self._unsaved_certificates[certificate.node] = certificate

    def _node_rows(self, node_ids: list[str] | set[str]) -> list[dict[str, Any]]:
        """The address-book rows of ``node_ids``, read from the book now."""

        now = self.runtime.now()
        rows: list[dict[str, Any]] = []
        for node_id in node_ids:
            info = self._book.get(node_id)
            if info is None or info.address is None:
                continue
            rows.append(
                {
                    "node_id": node_id,
                    "application": info.application,
                    "permissions": json.dumps(list(info.permissions)),
                    "address": json.dumps(info.address.to_dict()),
                    "last_seen_at": info.last_seen_at,
                    "path": info.path,
                    "rtt_ms": info.rtt_ms,
                    "protocols": json.dumps(list(info.protocols)) if info.protocols else None,
                    "stackemic_version": info.stackemic_version,
                    "application_version": info.application_version,
                    "replication_digest": info.replication_digest,
                    "updated_at": now,
                }
            )
        return rows

    def _write_store(
        self,
        rows: list[dict[str, Any]],
        certificates: list[Certificate],
        own: dict[str, Any] | None,
    ) -> None:
        """Write address-book rows, the own row, and certificates in one transaction. It blocks."""

        if not rows and not certificates and own is None:
            return
        with self.runtime.session() as session:
            for values in ([own] if own is not None else []) + rows:
                session.execute(
                    sqlite_insert(NETWORK_NODES_TABLE)
                    .values(**values)
                    .on_conflict_do_update(index_elements=["node_id"], set_=values)
                )
            for certificate in certificates:
                self.store_certificate(session, certificate)
            session.commit()

    async def _flush_store(self) -> None:
        """Write what the loop learned since the last flush, in a worker thread."""

        nodes, self._unsaved_nodes = self._unsaved_nodes, set()
        certificates, self._unsaved_certificates = self._unsaved_certificates, {}
        own, self._unsaved_self = self._unsaved_self, None
        rows = self._node_rows(nodes)
        if not rows and not certificates and own is None:
            return
        try:
            await asyncio.to_thread(self._write_store, rows, list(certificates.values()), own)
        except Exception:
            # Keep the writes for the next flush; what the loop learned since then is newer.
            self._unsaved_nodes |= nodes
            for certificate in certificates.values():
                self._keep_certificate(certificate)
            if self._unsaved_self is None:
                self._unsaved_self = own
            raise

    async def _store_loop(self) -> None:
        wake = self._store_wake
        assert wake is not None
        while True:
            await wake.wait()
            wake.clear()
            try:
                await self._flush_store()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("writing the address book failed; retrying", exc_info=True)
                wake.set()
                await asyncio.sleep(self.runtime.config.heartbeat_interval_seconds)

    def _own_digest(self) -> str | None:
        plan = self.runtime.replication_plan
        return plan.digest if plan is not None else None

    def _revoked_nodes(self) -> frozenset[str]:
        return self.runtime.revocations()[0]

    def _alive_window(self) -> float:
        config = self.runtime.config
        return min(
            config.heartbeat_interval_seconds
            * config.suspect_after_missed_heartbeats
            * GOSSIP_HOPS,
            config.dead_after_seconds / 2,
        )

    def _age(self, info: NodeInfo, now: float) -> float:
        reference = info.beat_changed_at if info.beat_changed_at is not None else info.learned_at
        return now - reference

    def _live(self, info: NodeInfo, now: float) -> bool:
        return (
            info.node_id in self._sessions
            or self._age(info, now) <= self.runtime.config.dead_after_seconds
        )

    def _state(self, info: NodeInfo, now: float) -> str:
        if info.node_id in self._sessions:
            return "connected"
        if info.incompatible:
            return "incompatible"
        age = self._age(info, now)
        if age <= self._alive_window():
            return "alive"
        if age <= self.runtime.config.dead_after_seconds:
            return "suspect"
        return "dead"

    def nodes(self) -> tuple[NodeView, ...]:
        config = self.runtime.config
        now = self.runtime.now()
        ledger = self.runtime.ledger
        views = [
            NodeView(
                node_id=self.runtime.node_id,
                application=self.runtime.application,
                permissions=tuple(sorted(self.runtime.permissions)),
                labels=config.labels,
                state="self",
                path=None,
                rtt_ms=None,
                advertised=dict(self._advertised_values),
                last_seen_at=None,
                protocol=None,
                protocols=self.runtime.protocols,
                stackemic_version=self.runtime.versions.stackemic,
                application_version=self.runtime.versions.application,
                replication_digest=self._own_digest(),
                queues=() if ledger is None else config.queues,
                resources=NodeResources() if ledger is None else ledger.current(),
            )
        ]
        targets = self._targets()
        for node_id in sorted(self._book):
            info = self._book[node_id]
            views.append(
                NodeView(
                    node_id=node_id,
                    application=info.application,
                    permissions=info.permissions,
                    labels=info.labels,
                    state=self._state(info, now),  # type: ignore[arg-type]
                    path=info.path,  # type: ignore[arg-type]
                    rtt_ms=info.rtt_ms,
                    advertised=dict(info.advertised),
                    last_seen_at=info.last_seen_at,
                    protocol=info.protocol,
                    protocols=info.protocols,
                    stackemic_version=info.stackemic_version,
                    application_version=info.application_version,
                    replication_digest=info.replication_digest,
                    view=node_id in targets,
                    release=self._release_of(info),
                    queues=info.queues,
                    resources=info.resources,
                )
            )
        return tuple(views)

    async def connect(self, node_id: str) -> PeerSession:
        """A session with ``node_id``: the existing one, or a new call session dialed now."""

        now = self.runtime.now()
        existing = self._sessions.get(node_id)
        if existing is not None:
            existing.last_used_at = now
            return existing
        if self.endpoint is None:
            raise PeerUnavailableError("peer is not reachable")
        info = self._book.get(node_id)
        if (
            node_id == self.runtime.node_id
            or info is None
            or info.address is None
            or info.incompatible
            or node_id in self._revoked_nodes()
        ):
            raise PeerUnavailableError("peer is not reachable")
        pending = self._connecting.get(node_id)
        if pending is None:
            pending = asyncio.ensure_future(self._connect_new(info))
            pending.add_done_callback(
                lambda done: done.exception() if not done.cancelled() else None
            )
            self._connecting[node_id] = pending
            pending.add_done_callback(lambda _: self._connecting.pop(node_id, None))
        session = await asyncio.shield(pending)
        session.last_used_at = self.runtime.now()
        return session

    async def _connect_new(self, info: NodeInfo) -> PeerSession:
        node_id = info.node_id
        timeout = self.runtime.config.rpc_timeout_seconds
        if node_id in self._dialing:
            # The dial loop is dialing this node: wait for its session.
            deadline = time.monotonic() + timeout
            while node_id in self._dialing and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
        else:
            self._dialing.add(node_id)
            try:
                async with asyncio.timeout(timeout):
                    await self._dial(info, "call")
            except asyncio.TimeoutError:
                pass
            finally:
                self._dialing.discard(node_id)
        session = self._sessions.get(node_id)
        if session is None:
            raise PeerUnavailableError("peer is not reachable")
        return session

    async def _close_idle(self) -> None:
        """Close the call sessions that this node dialed and has not used for a while."""

        now = self.runtime.now()
        idle = self.runtime.config.idle_session_seconds
        for node_id, session in list(self._sessions.items()):
            if (
                session.purpose == "call"
                and session.dialer == self.runtime.node_id
                and not session.holds
                and now - session.last_used_at > idle
            ):
                self._sessions.pop(node_id, None)
                self._mark_nodes_changed()
                await session.connection.close(CLOSE_IDLE, "idle")

    def record_version(self, node_id: str) -> int:
        """The version of the member record held for ``node_id``, or 0 when none is held."""

        info = self._book.get(node_id)
        return 0 if info is None or info.record is None else info.record.version

    def recount_queued(self, *, new_work: bool = False) -> None:
        """Count the queued jobs again, then sign and push the own record when it changed.

        Call it on the network loop. ``new_work`` tells that a job became claimable: the record
        then gets a new version even when the counts are the same. A claim and a new job can leave
        the counts as they were, and a runner that asked at the current version and got no job
        asks again only for a newer version. One task counts at a time: a call during a count
        runs one more count after it.
        """

        self._new_work = self._new_work or new_work
        self._recount_wanted = True
        if self._recount_task is None or self._recount_task.done():
            self._recount_task = self._spawn(self._recount_loop())

    async def _recount_loop(self) -> None:
        while self._recount_wanted:
            self._recount_wanted = False
            try:
                self._queued = await asyncio.to_thread(self.runtime.dispatch.queued_counts)
            except Exception as error:
                logger.debug("queued job summary failed: %s", error)
                continue
            if self._refresh_own():
                self._schedule_push()

    def queued_of(self, node_id: str) -> dict[str, int]:
        """The queued job counts that ``node_id`` advertises in its member record."""

        info = self._book.get(node_id)
        queued = None if info is None or info.record is None else info.record.info.get("queued")
        return dict(queued) if isinstance(queued, Mapping) else {}

    def sessions(self) -> list[PeerSession]:
        return list(self._sessions.values())

    def view_sessions(self) -> list[PeerSession]:
        """The sessions that replicate: the ones this node dialed as view targets and the inbound view ones."""

        return [held for held in self._sessions.values() if held.purpose == "view"]

    def view_targets(self) -> frozenset[str]:
        """The node IDs this node chose as its view."""

        return frozenset(self._targets())

    def _outbound_view_sessions(self) -> list[PeerSession]:
        return [
            held
            for held in self._sessions.values()
            if held.purpose == "view" and held.dialer == self.runtime.node_id
        ]

    def _targets(self) -> set[str]:
        return self._near | self._far

    def _candidates_for_view(self, now: float) -> dict[str, NodeInfo]:
        """The members this node may keep as view targets."""

        revoked = self._revoked_nodes()
        return {
            info.node_id: info
            for info in self._book.values()
            if info.node_id not in revoked
            and not info.incompatible
            and info.address is not None
            and info.busy_until <= now
        }

    def _is_live_candidate(self, info: NodeInfo, now: float) -> bool:
        """Whether ``info`` is a first-choice target: alive, or not yet tried and not failing.

        A node that has not been heard from yet (the bootstrap address, a stored book row) stays a
        first choice until its dials fail: its first dial is how it becomes alive. Suspect and dead
        nodes only fill the slots that live nodes leave free, so a small network keeps retrying
        a node that went away.
        """

        if info.beat_changed_at is None:
            return info.failures < 3
        return self._state(info, now) in ("connected", "alive")

    @staticmethod
    def _nearness(info: NodeInfo) -> tuple[bool, float, float]:
        rtt = info.rtt_ms if info.rtt_ms is not None else float("inf")
        return (info.path != "direct", rtt, random.random())

    def _maintain_view(self, now: float) -> None:
        """Keep ``view_size`` targets: half the nearest members, half random ones."""

        size = self.runtime.config.view_size
        candidates = self._candidates_for_view(now)
        self._near &= candidates.keys()
        self._far &= candidates.keys()
        if len(candidates) <= size:
            # A small network is a full mesh.
            self._near, self._far = set(candidates), set()
            self._rotated_at = now
            return
        live = {
            node_id for node_id, info in candidates.items() if self._is_live_candidate(info, now)
        }
        pool = [info for node_id, info in candidates.items() if node_id not in self._targets()]
        # A target that is not live makes room for a node that is.
        free_live = sum(1 for info in pool if info.node_id in live)
        for node_id in sorted(self._targets() - live)[:free_live]:
            self._near.discard(node_id)
            self._far.discard(node_id)
            pool.append(candidates[node_id])
        self._replace_failed_targets(candidates, live)
        pool = [info for node_id, info in candidates.items() if node_id not in self._targets()]
        nearest_wanted = size - size // 2
        while len(self._targets()) < size and pool:
            preferred = [info for info in pool if info.node_id in live] or pool
            if len(self._near) < nearest_wanted:
                chosen = min(preferred, key=self._nearness)
                self._near.add(chosen.node_id)
            else:
                chosen = random.choice(preferred)
                self._far.add(chosen.node_id)
            pool.remove(chosen)
        if self._rotated_at == 0.0:
            self._rotated_at = now
        elif now - self._rotated_at >= VIEW_ROTATION_SECONDS and self._far:
            fresh = [info for info in pool if info.node_id in live]
            if fresh:
                self._far.discard(random.choice(sorted(self._far)))
                self._far.add(random.choice(fresh).node_id)
                self._rotated_at = now

    def _replace_failed_targets(self, candidates: dict[str, NodeInfo], live: set[str]) -> None:
        """Give the slot of a target that does not answer to a node that failed less often.

        Without a live node to choose, a node would otherwise dial the same targets for ever, and
        two nodes that still reach each other would not meet.
        """

        for targets in (self._near, self._far):
            for node_id in sorted(targets - live - self._dialing):
                spare = [
                    info
                    for other, info in candidates.items()
                    if other not in self._targets()
                    and other not in live
                    and info.failures < candidates[node_id].failures
                ]
                if spare:
                    chosen = min(spare, key=lambda info: (info.failures, self._nearness(info)))
                    targets.discard(node_id)
                    targets.add(chosen.node_id)

    async def _close_dropped_views(self) -> None:
        """Close the view sessions this node dialed to nodes that left the view.

        A session that a stream, a download, or a recent call uses becomes a call session
        instead: it closes once it is idle.
        """

        targets = self._targets()
        now = self.runtime.now()
        idle = self.runtime.config.idle_session_seconds
        for node_id, held in list(self._sessions.items()):
            if (
                held.purpose == "view"
                and held.dialer == self.runtime.node_id
                and node_id not in targets
            ):
                if held.holds or now - held.last_used_at <= idle:
                    held.purpose = "call"
                    continue
                self._sessions.pop(node_id, None)
                self._mark_nodes_changed()
                await held.connection.close(CLOSE_NORMAL, "left the view")

    async def _promote(self, info: NodeInfo, held: PeerSession) -> None:
        """Ask the callee to count a call session of this node as a view session."""

        config = self.runtime.config
        try:
            answer = await request(
                held.connection,
                "network.view",
                {},
                max_bytes=config.max_message_bytes,
                timeout=config.rpc_timeout_seconds,
            )
            accepted = answer.get("accepted") is True
        except NetworkError as error:
            logger.debug("view request to %s failed: %s", info.node_id, error)
            accepted = False
        finally:
            self._promoting.discard(info.node_id)
        if accepted:
            held.purpose = "view"
        else:
            info.busy_until = self.runtime.now() + VIEW_BUSY_SECONDS

    def set_advertised(self, key: str, value: Any) -> None:
        """Set what this node advertises under ``key``; ``None`` removes it. Runs on the network loop."""

        if key not in self.runtime.config.advertised_keys:
            raise NetworkConfigError(
                f"advertised key {key!r} is not in Network(advertised_keys=...)"
            )
        values = dict(self._advertised_values)
        if value is None:
            values.pop(key, None)
        else:
            values[key] = value
        try:
            sizes = {name: len(canonical_bytes({name: item})) for name, item in values.items()}
            total = len(canonical_bytes(values))
        except (TypeError, ValueError) as error:
            raise ValueError(f"the advertised value of {key!r} is not JSON") from error
        if total > MAX_ADVERTISED_BYTES:
            listed = ", ".join(f"{name}: {size} bytes" for name, size in sorted(sizes.items()))
            raise AdvertisementTooLargeError(
                f"the advertised values have {total} bytes, more than {MAX_ADVERTISED_BYTES} ({listed})"
            )
        self._advertised_values = values
        if self._refresh_own():
            self._schedule_push()

    def _mark_nodes_changed(self) -> None:
        """Publish the node events of what changed, once for each loop turn."""

        if self._nodes_scheduled:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._nodes_scheduled = True
        loop.call_soon(self._publish_node_changes)

    def _publish_node_changes(self) -> None:
        self._nodes_scheduled = False
        live = self.runtime.app.live
        for view in self.nodes():
            held = self._book.get(view.node_id)
            version = None if held is None or held.record is None else held.record.version
            if view.state == "self" and self._own is not None:
                version = self._own.version
            key = (view.state, version, view.application_version, view.release)
            if self._published.get(view.node_id) == key:
                continue
            self._published[view.node_id] = key
            data: dict[str, Any] = {
                "state": view.state,
                "version": version,
                "application_version": view.application_version,
                "release": view.release,
            }
            if view.state == "self":
                # The own record also says whether this node runs the network, and why not.
                data.update(network_state="joined", reason=None)
            live.publish("network.nodes", key=view.node_id, data=data)

    def _schedule_push(self) -> None:
        """Send new member records to the view sessions soon, at most once for each interval."""

        if self._push_handle is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        delay = max(0.0, self._pushed_at + RECORD_PUSH_MIN_INTERVAL_SECONDS - loop.time())
        self._push_handle = loop.call_later(delay, self._push_records)

    def _push_records(self) -> None:
        self._push_handle = None
        self._pushed_at = asyncio.get_running_loop().time()
        for session in self.view_sessions():
            if session.node_id in self._beating:
                self._repush.add(session.node_id)
                continue
            self._beating.add(session.node_id)
            self._spawn(self._beat_session(session))

    # ---- hello ---------------------------------------------------------

    def _hello_body(self, purpose: str) -> dict[str, Any]:
        assert self.endpoint is not None and self.runtime.certificate is not None
        return {
            "purpose": purpose,
            "member": "full",
            "certificate": self.runtime.certificate.to_json(),
            "application": self.runtime.application,
            "address": self.endpoint.address().to_dict(),
            "labels": list(self.runtime.config.labels),
            "protocols": list(self.runtime.protocols),
            "stackemic_version": self.runtime.versions.stackemic,
            "application_version": self.runtime.versions.application,
            "replication_digest": self._own_digest(),
        }

    def _verify_hello(
        self, connection: PeerConnection, body: Mapping[str, Any], *, allow_superseded: bool = False
    ) -> Hello:
        certificate = Certificate.from_json(str(body.get("certificate", "")))
        self.runtime.verify(certificate, allow_superseded=allow_superseded)
        if certificate.node != connection.remote_node_id:
            raise MembershipError("certificate does not belong to the connected node")
        application = body.get("application")
        if not isinstance(application, str):
            raise MembershipError("hello is missing the application")
        if application != certificate.application:
            raise PeerUnauthorizedError("hello application does not match the certificate")
        address = PeerAddress.from_dict(body.get("address") or {})
        if address.node_id != certificate.node:
            raise MembershipError("hello address does not belong to the certificate node")
        purpose = body.get("purpose")
        if purpose not in ("view", "call"):
            raise MembershipError("hello purpose is invalid")
        member = body.get("member")
        if member not in ("full", "light"):
            raise MembershipError("hello member is invalid")
        if member == "light" and purpose != "call":
            raise PeerUnauthorizedError("a light member opens only call sessions")
        return Hello(
            purpose=purpose,
            member=member,
            certificate=certificate,
            application=application,
            address=address,
            labels=_labels_of(body),
            protocols=_protocols_of(body),
            stackemic_version=_version_text(body, "stackemic_version", 64),
            application_version=_version_text(body, "application_version", 255),
            replication_digest=_version_text(body, "replication_digest", 64),
        )

    def _learn_hello(self, hello: Hello) -> NodeInfo:
        info = self.learn(
            hello.address,
            application=hello.application,
            permissions=hello.certificate.permissions,
            labels=hello.labels,
        )
        info.protocols = hello.protocols
        info.stackemic_version = hello.stackemic_version
        info.application_version = hello.application_version
        info.replication_digest = hello.replication_digest
        return info

    def _record_incompatible(self, hello: Hello) -> None:
        info = self._learn_hello(hello)
        info.incompatible = True
        info.protocol = None
        self._persist([info.node_id])
        logger.warning(
            "node %s speaks peer protocols %s and this node speaks %s; they cannot connect",
            info.node_id,
            list(hello.protocols),
            list(self.runtime.protocols),
        )

    def _own_versions(self) -> tuple[str | None, str | None, str | None]:
        return (
            self.runtime.versions.stackemic,
            self.runtime.versions.application,
            self._own_digest(),
        )

    def _release_of(self, info: NodeInfo) -> ReleaseRelation:
        return release_relation(
            self.runtime.versions.application,
            self._own_digest(),
            info.application_version,
            info.replication_digest,
        )

    def _warn_skew(self, info: NodeInfo) -> None:
        theirs = (info.stackemic_version, info.application_version, info.replication_digest)
        if theirs == self._own_versions() or info.warned == theirs:
            return
        info.warned = theirs
        release = self._release_of(info)
        logger.warning(
            "node %s runs stackemic %s, application %s, replication plan %s (%s release); this "
            "node runs stackemic %s, application %s, replication plan %s",
            info.node_id,
            *theirs,
            release,
            *self._own_versions(),
        )
        kind = _RELEASE_EVENTS.get(release)
        if kind is not None:
            self.runtime.replication_event(
                ReplicationEvent(
                    kind=kind,
                    node_id=info.node_id,
                    application_version=info.application_version,
                    replication_digest=info.replication_digest,
                )
            )

    def explain_refusal(self, node_id: str, error: PeerCallError) -> PeerCallError:
        """``error`` with the version difference added when ``node_id`` runs other versions."""

        info = self._book.get(node_id)
        if error.code != "peer_unauthorized" or info is None:
            return error
        stackemic, application, _ = self._own_versions()
        if (info.stackemic_version, info.application_version) == (stackemic, application):
            return error
        return PeerCallError(
            error.code,
            f"{error.message}; node {node_id} runs stackemic {info.stackemic_version} and "
            f"application {info.application_version}, this node runs stackemic {stackemic} "
            f"and application {application}",
            error.status,
        )

    def _admit(self, session: PeerSession, hello: Hello, version: int) -> None:
        session.certificate = hello.certificate
        session.renewal_only = self.runtime.is_superseded(hello.certificate)
        session.application = hello.certificate.application
        session.address = hello.address
        session.protocol = version
        info = self._learn_hello(hello)
        info.incompatible = False
        info.protocol = version
        self._warn_skew(info)
        self._save_certificate(hello.certificate)
        info.failures = 0
        info.last_seen_at = self.runtime.now()
        info.beat_changed_at = info.last_seen_at
        self._apply_path(info, session)
        self._persist([info.node_id])

    def _admit_light(self, session: PeerSession, hello: Hello, version: int) -> None:
        """Admit a light member as a call session: it never enters the book, view or replication."""

        session.certificate = hello.certificate
        session.renewal_only = self.runtime.is_superseded(hello.certificate)
        session.application = hello.certificate.application
        session.address = hello.address
        session.protocol = version
        session.purpose = "call"
        session.light = True
        session.labels = hello.labels
        session.connected_at = session.last_used_at = self.runtime.now()
        self._save_certificate(hello.certificate)

    @staticmethod
    def _apply_path(info: NodeInfo, session: PeerSession) -> None:
        info.path = session.connection.path()
        info.rtt_ms = session.connection.rtt_ms()

    async def _on_hello(self, session: PeerSession, body: dict[str, Any]) -> Mapping[str, Any]:
        hello = self._verify_hello(
            session.connection, body, allow_superseded=membership.is_admin(self.runtime)
        )
        version = protocol.choose_protocol(self.runtime.protocols, hello.protocols)
        if version is None:
            # Answer with this node's hello so that the dialer records it too; the session stays
            # without a certificate, and the hello watchdog closes it.
            self._record_incompatible(hello)
            return self._hello_body(hello.purpose)
        if hello.member == "light":
            self._admit_light(session, hello, version)
            self._register_session(session)
            return self._hello_body("call")
        if hello.purpose == "view" and self._inbound_views() >= 2 * self.runtime.config.view_size:
            session.purpose = "call"
        else:
            session.purpose = hello.purpose
        self._admit(session, hello, version)
        self._register_session(session)
        return self._hello_body(session.purpose)

    def _inbound_views(self, excluding: str | None = None) -> int:
        return sum(
            1
            for held in self._sessions.values()
            if held.purpose == "view"
            and held.dialer != self.runtime.node_id
            and held.node_id != excluding
        )

    async def _on_members(self, session: PeerSession, body: dict[str, Any]) -> Mapping[str, Any]:
        """The live members that a caller can dial: this node first, then the connected or alive ones."""

        assert self.runtime.certificate is not None
        now = self.runtime.now()
        members: list[dict[str, Any]] = [
            {
                "node_id": self.runtime.node_id,
                "address": self.local_address().to_dict(),
                "application": self.runtime.application,
                "permissions": sorted(self.runtime.certificate.permissions),
                "state": "connected",
            }
        ]
        revoked, _ = self.runtime.revocations()
        for node_id in sorted(self._book):
            info = self._book[node_id]
            state = self._state(info, now)
            if (
                node_id in revoked
                or info.incompatible
                or info.address is None
                or state not in ("connected", "alive")
                or info.application is None
            ):
                continue
            members.append(
                {
                    "node_id": node_id,
                    "address": info.address.to_dict(),
                    "application": info.application,
                    "permissions": sorted(info.permissions),
                    "state": state,
                }
            )
            if len(members) >= MAX_BOOK_NODES:
                break
        return {"members": members}

    async def _on_view(self, session: PeerSession, body: dict[str, Any]) -> Mapping[str, Any]:
        """Count a call session of the caller as one of this node's inbound view sessions."""

        if session.purpose == "view":
            return {"accepted": True}
        if self._inbound_views(session.node_id) >= 2 * self.runtime.config.view_size:
            return {"accepted": False}
        session.purpose = "view"
        return {"accepted": True}

    def _register_session(self, session: PeerSession) -> None:
        """Keep one connection per node: the one whose dialer has the lower node ID."""

        node_id = session.node_id
        existing = self._sessions.get(node_id)
        if existing is None or existing is session:
            self._sessions[node_id] = session
            self._mark_nodes_changed()
            self.runtime.replication.session_opened(session)
            self._publish_light(session, "open", None)
            return
        if session.dialer <= existing.dialer:
            self._sessions[node_id] = session
            self._mark_nodes_changed()
            self.runtime.replication.session_opened(session)
            self._publish_light(session, "open", None)
            loser = existing
        else:
            loser = session
        self._spawn(self._close_duplicate(loser))

    def _drop_session(self, node_id: str, session: PeerSession, reason: str) -> None:
        """Remove the session if it is the held one, and announce a light session that ends."""

        if self._sessions.get(node_id) is not session:
            return
        del self._sessions[node_id]
        self._mark_nodes_changed()
        if session.light:
            self._publish_light(session, "closed", reason)

    def _publish_light(self, session: PeerSession, state: str, reason: str | None) -> None:
        if not session.light:
            return
        self.runtime.app.live.publish(
            "network.light_sessions",
            key=session.node_id,
            data={"state": state, "reason": reason},
        )

    def light_sessions(self) -> tuple[LightSessionView, ...]:
        """The light sessions that this node holds. They are local state and never replicate."""

        views = []
        for session in self._sessions.values():
            certificate = session.certificate
            if not session.light or certificate is None:
                continue
            views.append(
                LightSessionView(
                    node_id=session.node_id,
                    application=session.application,
                    permissions=tuple(certificate.permissions),
                    labels=session.labels,
                    path=session.connection.path(),
                    rtt_ms=session.connection.rtt_ms(),
                    connected_at=session.connected_at,
                    last_seen_at=session.last_used_at,
                    expires_at=certificate.expires_at,
                )
            )
        return tuple(sorted(views, key=lambda view: view.node_id))

    async def _close_duplicate(self, loser: PeerSession) -> None:
        """Close a duplicate connection after the other node can apply the same rule.

        Both nodes keep the connection whose dialer has the lower node ID, but each node applies
        the rule when its own hello exchange ends. Until then the other node can still send a
        request on the losing connection, so that connection keeps serving for a grace period.
        """

        await asyncio.sleep(DUPLICATE_CLOSE_GRACE_SECONDS)
        await loser.connection.close(CLOSE_NORMAL, "duplicate")

    # ---- heartbeat -----------------------------------------------------

    def _own_info(self) -> dict[str, Any]:
        certificate = self.runtime.certificate
        assert certificate is not None
        ledger = self.runtime.ledger
        capacity: dict[str, Any] = {}
        if ledger is not None:
            capacity = {
                "resources": ledger.published().to_wire(),
                "queues": list(self.runtime.config.queues),
            }
        return {
            **capacity,
            "application": self.runtime.application,
            "address": self.local_address().to_dict(),
            "labels": list(self.runtime.config.labels),
            "advertised": dict(self._advertised_values),
            "queued": self._queued,
            "protocols": list(self.runtime.protocols),
            "stackemic_version": self.runtime.versions.stackemic,
            "application_version": self.runtime.versions.application,
            "replication_digest": self._own_digest(),
            "certificate": certificate.to_json(),
        }

    def _refresh_own(self) -> bool:
        """Sign a new own record when what this node says about itself changed, or when a job
        became claimable since the last one; tell whether it did."""

        if self.runtime.certificate is None:
            return False
        info = self._own_info()
        if self._own is not None and not self._new_work and dict(self._own.info) == info:
            return False
        # The first version comes from the clock: a restarted node signs a higher version than
        # the one its peers still hold.
        version = int(time.time() * 1000) if self._own is None else self._own.version + 1
        self._own = sign_record(self.runtime.node_seed, self.runtime.node_id, version, info)
        self._new_work = False
        self._mark_nodes_changed()
        return True

    def resources_changed(self) -> None:
        """Sign and push the own record when the published resources changed. Network loop only."""

        if self._refresh_own():
            self._schedule_push()

    def _records_for(self, peer: str | None) -> list[dict[str, Any]]:
        known = self._sent.setdefault(peer, {}) if peer is not None else {}
        now = self.runtime.now()
        records = [self._own] if self._own is not None else []
        records.extend(
            info.record
            for _, info in sorted(self._book.items())
            if info.record is not None and self._live(info, now)
        )
        wire: list[dict[str, Any]] = []
        for record in records:
            if record.version > known.get(record.node_id, 0):
                wire.append(record_to_wire(record))
                known[record.node_id] = record.version
            if len(wire) >= MAX_GOSSIP_RECORDS:
                break
        return wire

    def _own_beat_signature(self) -> str:
        """The signature of the own beat; computed once for each beat and own record version."""

        assert self._own is not None
        key = (self._beat, self._own.version)
        if self._beat_key != key or self._beat_signature is None:
            self._beat_key = key
            self._beat_signature = sign_beat(
                self.runtime.node_seed, self.runtime.node_id, key[0], key[1]
            )
        return self._beat_signature

    def _heartbeat_body(self, peer: str | None) -> dict[str, Any]:
        if self._own is None:
            return {"beats": {}, "records": []}
        now = self.runtime.now()
        beats: dict[str, list[Any]] = {
            self.runtime.node_id: [self._beat, self._own.version, self._own_beat_signature()]
        }
        for info in self._book.values():
            if info.beat_signature is not None and self._live(info, now):
                beats[info.node_id] = [info.beat, info.beat_version, info.beat_signature]
        return {"beats": beats, "records": self._records_for(peer)}

    def _absorb(self, session: PeerSession, body: Mapping[str, Any]) -> None:
        beats = body.get("beats")
        records = body.get("records")
        if (
            not isinstance(beats, Mapping)
            or len(beats) > MAX_BOOK_NODES
            or not isinstance(records, list)
            or len(records) > MAX_GOSSIP_RECORDS
        ):
            raise ProtocolError("heartbeat is malformed")
        parsed: dict[str, tuple[int, int, str]] = {}
        for node_id, entry in beats.items():
            if (
                not valid_node_id(node_id)
                or not isinstance(entry, list)
                or len(entry) != 3
                or any(type(item) is not int or item < 0 for item in entry[:2])
                or not isinstance(entry[2], str)
                or len(entry[2]) > MAX_BEAT_SIGNATURE_CHARS
            ):
                raise ProtocolError("heartbeat is malformed")
            parsed[node_id] = (entry[0], entry[1], entry[2])
        info = self._book.get(session.node_id)
        if info is None:
            return
        now = self.runtime.now()
        for raw in records:
            self._take_record(raw)
        # What the peer says it holds replaces what this node believes it sent.
        known = self._sent.setdefault(session.node_id, {})
        for node_id in tuple(known):
            if node_id not in parsed:
                del known[node_id]
        for node_id, (beat, version, signature) in parsed.items():
            known[node_id] = version
            member = self._book.get(node_id)
            if member is None or node_id == self.runtime.node_id:
                continue
            # An unsigned or forged beat is skipped: the stored beat stays as it was.
            if beat > member.beat and verify_beat(node_id, beat, version, signature):
                member.beat = beat
                member.beat_version = version
                member.beat_signature = signature
                member.beat_changed_at = now
                member.last_seen_at = now
        info.last_seen_at = now
        self._apply_path(info, session)
        self._dirty.add(info.node_id)
        self._mark_nodes_changed()

    def _take_record(self, raw: object) -> None:
        """Take a gossiped member record when it is newer than the one held and verifies."""

        try:
            # Most records of a heartbeat are held already: compare versions before any parsing.
            if isinstance(raw, Mapping):
                raw_node = raw.get("node")
                known = self._book.get(raw_node) if isinstance(raw_node, str) else None
                version = raw.get("version")
                if (
                    known is not None
                    and known.record is not None
                    and isinstance(version, int)
                    and version <= known.record.version
                ):
                    return
            record = record_from_wire(raw)
            node_id = record.node_id
            if node_id == self.runtime.node_id or node_id in self._revoked_nodes():
                return
            held = self._book.get(node_id)
            if held is None and len(self._book) >= MAX_BOOK_NODES:
                return
            certificate = verify_record(record, self.runtime)
            details = record.info
            address = _address_of(details.get("address"))
            application = details.get("application")
            if address is None or address.node_id != node_id or not isinstance(application, str):
                raise ProtocolError("member record is malformed")
            advertised = details.get("advertised")
            versions = (
                _version_text(details, "stackemic_version", 64),
                _version_text(details, "application_version", 255),
                _version_text(details, "replication_digest", 64),
            )
            protocols = _protocols_of(details)
        except (NetworkError, ValueError) as error:
            logger.warning("member record refused: %s", error)
            return
        info = self.learn(
            address,
            application=application,
            permissions=certificate.permissions,
            labels=_labels_of(details),
        )
        info.record = record
        info.advertised = (
            dict(advertised)
            if isinstance(advertised, Mapping)
            and len(canonical_bytes(dict(advertised))) <= MAX_ADVERTISED_BYTES
            else {}
        )
        info.protocols = protocols
        info.queues = _queues_of(details)
        resources = NodeResources.from_wire(details.get("resources"))
        if resources != info.resources:
            info.resources = resources
            self.runtime.dispatch_client.nodes_changed()
        info.stackemic_version, info.application_version, info.replication_digest = versions
        self.take_certificate(certificate)
        self._schedule_push()
        self.runtime.dispatch_client.origin_announced_work(node_id)

    def take_certificate(self, certificate: Certificate) -> None:
        """Store the certificate of a peer, and give it to the session of its node when newer."""

        self._save_certificate(certificate)
        session = self._sessions.get(certificate.node)
        if (
            session is not None
            and session.certificate is not None
            and certificate.issued_at > session.certificate.issued_at
        ):
            session.certificate = certificate
            session.renewal_only = self.runtime.is_superseded(certificate)

    async def _on_heartbeat(self, session: PeerSession, body: dict[str, Any]) -> Mapping[str, Any]:
        self._absorb(session, body)
        return self._heartbeat_body(session.node_id)

    async def _heartbeat_one(self, session: PeerSession) -> None:
        config = self.runtime.config
        try:
            answer = await request(
                session.connection,
                "network.heartbeat",
                self._heartbeat_body(session.node_id),
                max_bytes=config.max_message_bytes,
                timeout=config.rpc_timeout_seconds,
            )
            self._absorb(session, answer)
        except NetworkError as error:
            logger.debug("heartbeat to %s failed: %s", session.node_id, error)

    async def _beat_session(self, session: PeerSession) -> None:
        try:
            await self._heartbeat_one(session)
        finally:
            self._beating.discard(session.node_id)
            if session.node_id in self._repush:
                self._repush.discard(session.node_id)
                self._schedule_push()

    async def close_revoked(self) -> None:
        """Close the sessions of revoked nodes and of nodes whose certificate expired.

        A session with a superseded certificate ends too, except on the admin, which keeps it for
        renewal only.
        """

        revoked, _ = self.runtime.revocations()
        now = self.runtime.now()
        for node_id, session in list(self._sessions.items()):
            certificate = session.certificate
            if node_id in revoked:
                self._drop_session(node_id, session, "revoked")
                await self.runtime.streams.close_node(node_id, CLOSE_REVOKED, "revoked")
                await session.connection.close(CLOSE_REVOKED, "revoked")
            elif certificate is not None and self.runtime.is_superseded(certificate):
                if membership.is_admin(self.runtime):
                    session.renewal_only = True
                else:
                    self._drop_session(node_id, session, "superseded")
                    await self.runtime.streams.close_node(node_id, CLOSE_SUPERSEDED, "superseded")
                    await session.connection.close(CLOSE_SUPERSEDED, "superseded")
            elif certificate is not None and certificate.expires_at <= now:
                # Expiry is checked at hello; a peer that never renewed is not a
                # member any more, so its session ends too.
                self._drop_session(node_id, session, "expired")
                await self.runtime.streams.close_node(node_id, CLOSE_EXPIRED, "expired")
                await session.connection.close(CLOSE_EXPIRED, "expired")

    def _read_revocations_again(self) -> None:
        """Start one read of the revocation list; the next heartbeat closes the sessions.

        Another process, such as the CLI, can write a revocation and cannot notify a node that no
        runtime service runs. The heartbeat does not wait for the read: a slow database must not
        make this node look dead.
        """

        if self._revocation_read is None or self._revocation_read.done():
            self._revocation_read = asyncio.create_task(self._read_revocations())

    async def _read_revocations(self) -> None:
        try:
            await asyncio.to_thread(self.runtime.refresh_revocations)
        except Exception:
            logger.warning("reading the revocation list failed", exc_info=True)

    async def _heartbeat_loop(self) -> None:
        interval = self.runtime.config.heartbeat_interval_seconds
        while True:
            await asyncio.sleep(interval)
            try:
                self._beat += 1
                self.recount_queued()
                if self._refresh_own():
                    self._schedule_push()
                await self._close_idle()
                self._read_revocations_again()
                await self.close_revoked()
                now = self.runtime.now()
                # Each heartbeat runs on its own: a peer that does not answer holds only its own
                # heartbeat until the RPC timeout, never the heartbeats of the other peers.
                for session in self._outbound_view_sessions():
                    if session.node_id not in self._beating:
                        self._beating.add(session.node_id)
                        self._spawn(self._beat_session(session))
                if self._dirty and now - self._persisted_at >= PERSIST_SECONDS:
                    dirty, self._dirty = self._dirty, set()
                    self._persisted_at = now
                    self._persist(dirty)
                self._mark_nodes_changed()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("network heartbeat tick failed")

    # ---- accept and dial ----------------------------------------------

    def _spawn(self, coroutine: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def start(self) -> None:
        runtime = self.runtime
        self._store_wake = asyncio.Event()
        self._fill_book(await asyncio.to_thread(self._read_book))
        self.endpoint = await runtime.config.transport.bind(
            secret_key=runtime.node_seed, alpns=[PEER_ALPN, JOIN_ALPN]
        )
        if runtime.certificate is not None:
            # Every node lists itself, with the address it has now (a join writes no own row).
            self.record_self(self.endpoint.address(), runtime.certificate)
        self._refresh_own()
        # A started node lists itself in its database before it serves its first peer.
        await self._flush_store()
        self._spawn(self._store_loop())
        self._spawn(self._accept_loop())
        self._spawn(self._dial_loop())
        self._spawn(self._heartbeat_loop())
        self._mark_nodes_changed()

    async def stop(self) -> None:
        if self._push_handle is not None:
            self._push_handle.cancel()
            self._push_handle = None
        for task in tuple(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._revocation_read is not None:
            # A thread cannot be cancelled: its read must not end in a stopped network.
            await self._revocation_read
            self._revocation_read = None
        try:
            await self._flush_store()
        except Exception:
            logger.warning("writing the address book at stop failed", exc_info=True)
        self._store_wake = None
        for session in list(self._sessions.values()):
            await session.connection.close(CLOSE_GOING_AWAY, "shutdown")
        self._sessions.clear()
        for task in tuple(self._connection_tasks):
            task.cancel()
        await asyncio.gather(*self._connection_tasks, return_exceptions=True)
        if self.endpoint is not None:
            await self.endpoint.close()
            self.endpoint = None

    async def _accept_loop(self) -> None:
        assert self.endpoint is not None
        while True:
            connection = await self.endpoint.accept()
            if connection is None:
                return
            task = asyncio.create_task(self._handle_incoming(connection))
            self._connection_tasks.add(task)
            task.add_done_callback(self._connection_tasks.discard)

    async def _handle_incoming(self, connection: PeerConnection) -> None:
        session = PeerSession(
            connection, connection.remote_node_id, dialer=connection.remote_node_id
        )
        for key, waiting in list(self._pending.items()):
            if waiting.certificate is not None:
                del self._pending[key]
        same_node = sum(
            1 for waiting in self._pending.values() if waiting.node_id == session.node_id
        )
        if same_node >= MAX_PENDING_PER_NODE:
            await connection.close(CLOSE_TRY_AGAIN, "busy")
            return
        if len(self._pending) >= MAX_PENDING_CONNECTIONS:
            # The oldest waiting connection gives way to the new one.
            oldest_key = next(iter(self._pending))
            oldest = self._pending.pop(oldest_key)
            await oldest.connection.close(CLOSE_TRY_AGAIN, "busy")
        self._pending[id(session)] = session
        watchdog = asyncio.create_task(self._hello_watchdog(session))
        try:
            if connection.alpn == JOIN_ALPN:
                await membership.serve_join(self.runtime, connection)
                return
            await self._run_session(session)
        finally:
            watchdog.cancel()
            self._pending.pop(id(session), None)

    async def _hello_watchdog(self, session: PeerSession) -> None:
        # A join never gets a certificate, so a join that does not end in time is closed here too.
        join = session.connection.alpn == JOIN_ALPN
        await asyncio.sleep(
            protocol.JOIN_TIMEOUT_SECONDS if join else protocol.HELLO_TIMEOUT_SECONDS
        )
        if session.certificate is None:
            await session.connection.close(CLOSE_POLICY, "hello timeout")

    async def _run_session(self, session: PeerSession) -> None:
        config = self.runtime.config

        async def on_unauthorized() -> None:
            await session.connection.close(CLOSE_POLICY, "unauthorized")

        try:
            await serve_connection(
                session,
                self.registry,
                max_bytes=config.max_message_bytes,
                on_unauthorized=on_unauthorized,
                light_stream_budget=config.light_stream_budget,
                clock=self.runtime.now,
                router=self.runtime.streams,
            )
        finally:
            self._drop_session(session.node_id, session, "ended")
            await session.connection.close(CLOSE_NORMAL, "ended")

    async def _dial(self, info: NodeInfo, purpose: str) -> None:
        if self.endpoint is None or info.address is None:
            # The network stopped after the caller checked it, so there is no session to open.
            return
        config = self.runtime.config
        connection: PeerConnection | None = None
        try:
            async with asyncio.timeout(config.rpc_timeout_seconds):
                connection = await self.endpoint.connect(info.address, PEER_ALPN)
            session = PeerSession(
                connection, connection.remote_node_id, dialer=self.runtime.node_id
            )
            answer = await request(
                connection,
                "network.hello",
                self._hello_body(purpose),
                max_bytes=config.max_message_bytes,
                timeout=config.rpc_timeout_seconds,
            )
            hello = self._verify_hello(
                connection, answer, allow_superseded=membership.is_admin(self.runtime)
            )
        except (NetworkError, OSError, asyncio.TimeoutError) as error:
            info.failures += 1
            info.next_dial_at = self.runtime.now() + self._backoff(info.failures)
            if isinstance(error, PeerCallError) and error.code == PeerRevokedError.code:
                self.runtime.record_revocation_refusal(info.node_id, error.message)
            # The peer refused this node's certificate as superseded: renew it now. A peer whose
            # own certificate this node refuses as superseded does not make this node renew.
            if isinstance(error, PeerCallError) and error.code == CertificateSupersededError.code:
                self.runtime.request_renewal()
            logger.debug("dial to %s failed: %s", info.node_id, error)
            if connection is not None:
                await connection.close(CLOSE_PROTOCOL, "hello failed")
            return
        if hello.member == "light":
            # A full member never dials a light member, so this answer is not from a member.
            await connection.close(CLOSE_PROTOCOL, "hello failed")
            return
        version = protocol.choose_protocol(self.runtime.protocols, hello.protocols)
        if version is None:
            self._record_incompatible(hello)
            info.failures += 1
            info.next_dial_at = self.runtime.now() + self._backoff(info.failures)
            await connection.close(CLOSE_PROTOCOL, "protocol incompatible")
            return
        session.purpose = hello.purpose
        session.last_used_at = self.runtime.now()
        if purpose == "view" and hello.purpose == "call":
            info.busy_until = self.runtime.now() + VIEW_BUSY_SECONDS
        self._admit(session, hello, version)
        self._register_session(session)
        task = asyncio.create_task(self._run_session(session))
        self._connection_tasks.add(task)
        task.add_done_callback(self._connection_tasks.discard)

    def _backoff(self, failures: int) -> float:
        scale: float = self.runtime.config.heartbeat_interval_seconds / 2.0
        delay: float = min(2**failures, 60) * scale * random.uniform(0.8, 1.2)
        return delay

    async def _dial_loop(self) -> None:
        interval = self.runtime.config.heartbeat_interval_seconds
        while True:
            await asyncio.sleep(interval)
            try:
                now = self.runtime.now()
                self._maintain_view(now)
                await self._close_dropped_views()
                for node_id in sorted(self._targets()):
                    info = self._book.get(node_id)
                    if info is None:
                        continue
                    held = self._sessions.get(node_id)
                    if held is not None:
                        if (
                            held.purpose == "call"
                            and held.dialer == self.runtime.node_id
                            and node_id not in self._promoting
                        ):
                            self._promoting.add(node_id)
                            held.last_used_at = now
                            self._spawn(self._promote(info, held))
                    elif node_id not in self._dialing and info.next_dial_at <= now:
                        self._dialing.add(node_id)
                        self._spawn(self._dial_guarded(info))
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("network dial tick failed")

    async def _dial_guarded(self, info: NodeInfo) -> None:
        try:
            await self._dial(info, "view")
        finally:
            self._dialing.discard(info.node_id)


__all__ = ["NodeInfo", "PeerManager"]
