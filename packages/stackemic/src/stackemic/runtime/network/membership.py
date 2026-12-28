"""Network membership: init, invite, join, leave, renew, and revoke."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import shutil
import time
import uuid
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from sqlalchemy import delete, func, select, update

from stackemic.access import ADMIN, AccessError, ResolvedGrant, validate_permission_name
from stackemic.mesh import (
    Certificate,
    InviteTicket,
    LightMemberView,
    MembershipError,
    NetworkConfigError,
    NetworkError,
    PeerAddress,
    PeerCallError,
    PeerConnection,
    PeerRevokedError,
    PeerUnavailableError,
    ProtocolError,
)
from stackemic.mesh.admission import validate_labels
from stackemic.mesh.certificates import issue_certificate, secret_digest, verify_certificate
from stackemic.mesh.framing import CLOSE_NORMAL
from stackemic.mesh.identity import (
    ADMIN_ID_FILE,
    CERTIFICATE_FILE,
    NETWORK_KEY_FILE,
    NETWORK_PUBLIC_FILE,
    ensure_private_dir,
    load_seed,
    public_id,
    read_private_text,
    valid_node_id,
)
from stackemic.mesh.protocol import JOIN_ALPN, JOIN_TIMEOUT_SECONDS, PEER_ALPN
from stackemic.mesh.schema import (
    NETWORK_CERTIFICATES_TABLE,
    NETWORK_GRANTS_TABLE,
    NETWORK_INVITES_TABLE,
    NETWORK_NODES_TABLE,
    NETWORK_REVOCATIONS_TABLE,
)
from stackemic.security.files import write_private_text

from .replication.capture import write_framework_row
from .rpc import OperationRegistry, PeerSession, request, serve_connection

if TYPE_CHECKING:
    from .runtime import NetworkRuntime

logger = logging.getLogger("stackemic.network")

# The folder of the key directory that keeps the membership files a join replaces.
MEMBERSHIP_BACKUP_DIR = "membership-backups"


def _runtime(app: Any) -> "NetworkRuntime":
    runtime: "NetworkRuntime | None" = getattr(app, "network", None)
    if runtime is None:
        raise NetworkConfigError(
            "Node network is disabled. Pass network=Network(...) to Stackemic."
        )
    return runtime


def is_admin(runtime: "NetworkRuntime") -> bool:
    """Whether this node is the network admin: it holds the key and ``admin.id`` names it."""

    if (
        ADMIN not in runtime.configured_permissions
        or not (runtime.key_dir / NETWORK_KEY_FILE).is_file()
    ):
        return False
    try:
        return runtime.admin_id == runtime.node_id
    except MembershipError:
        return False


def _network_seed(runtime: "NetworkRuntime") -> bytes:
    if not is_admin(runtime):
        raise MembershipError("This node is not the network admin.")
    return load_seed(runtime.key_dir / NETWORK_KEY_FILE)


def local_address(runtime: "NetworkRuntime") -> PeerAddress:
    return runtime.peers.local_address()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (ValueError, TypeError) as error:
        raise ProtocolError("secret is malformed") from error


def _store_membership(
    runtime: "NetworkRuntime",
    network_id: str,
    certificate: Certificate,
    admin_id: str | None = None,
) -> None:
    if admin_id is not None:
        write_private_text(runtime.key_dir / ADMIN_ID_FILE, admin_id)
        runtime._admin_id = admin_id
    write_private_text(runtime.key_dir / NETWORK_PUBLIC_FILE, network_id)
    write_private_text(runtime.key_dir / CERTIFICATE_FILE, certificate.to_json())
    runtime.network_id = network_id
    runtime.certificate = certificate


def _backup_membership(runtime: "NetworkRuntime") -> Path | None:
    """Copy the membership files that a join or a new admin certificate replaces.

    The copies go to a new private folder in ``MEMBERSHIP_BACKUP_DIR`` of the key directory.
    Returns the folder, or None when the node holds no membership file.
    """

    present = [
        name
        for name in (NETWORK_PUBLIC_FILE, CERTIFICATE_FILE, ADMIN_ID_FILE)
        if (runtime.key_dir / name).is_file()
    ]
    if not present:
        return None
    root = ensure_private_dir(
        runtime.key_dir / MEMBERSHIP_BACKUP_DIR, error=MembershipError, label="membership backup"
    )
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(runtime.now()))
    folder = ensure_private_dir(
        root / f"{stamp}-{uuid.uuid4().hex[:8]}", error=MembershipError, label="membership backup"
    )
    for name in present:
        shutil.copyfile(runtime.key_dir / name, folder / name)
        os.chmod(folder / name, 0o600)
    logger.info("kept the replaced membership files of node %s in %s", runtime.node_id, folder)
    return folder


def _adopt_certificate(
    runtime: "NetworkRuntime",
    network_id: str,
    certificate: Certificate,
    admin_id: str | None = None,
) -> None:
    """Store ``certificate`` as this node's membership and write it into the own address-book row.

    The heartbeat signs a new own member record when the certificate changes, so the peers
    learn the new certificate and its roles by gossip.
    """

    _store_membership(runtime, network_id, certificate, admin_id)
    runtime.peers.record_self(local_address(runtime), certificate)


def init_network(app: Any) -> dict[str, Any]:
    """Create the network signing key and the admin's own certificate.

    On the admin, when the network key exists but the membership cannot be used (for example a
    certificate of an older version), it signs a new admin certificate with that key instead.
    """

    runtime = _runtime(app)
    if ADMIN not in runtime.configured_permissions:
        raise MembershipError("network init requires the admin permission in Network(roles=...)")
    key_path = runtime.key_dir / NETWORK_KEY_FILE
    if key_path.exists():
        return _resign_admin(runtime, load_seed(key_path))
    from stackemic.mesh.identity import load_or_create_seed

    seed = load_or_create_seed(key_path)
    certificate = issue_certificate(
        network_seed=seed,
        node=runtime.node_id,
        application=runtime.application,
        permissions=tuple(sorted(runtime.configured_permissions)),
        tenant=None,
        ttl_seconds=certificate_ttl(runtime, runtime.config.roles),
        now=runtime.now(),
    )
    _adopt_certificate(runtime, public_id(seed), certificate, runtime.node_id)
    return {"network": public_id(seed), "node": runtime.node_id}


def _stored_text(runtime: "NetworkRuntime", name: str) -> str | None:
    try:
        return read_private_text(runtime.key_dir / name).strip()
    except MembershipError:
        return None


def _resign_admin(runtime: "NetworkRuntime", seed: bytes) -> dict[str, Any]:
    """Sign a new certificate for the admin with its existing network key.

    Only when the membership of the admin cannot be used: the network keeps its ID, and the
    certificates of the other nodes stay valid. A usable membership, or membership files that
    name another network or admin, refuse.
    """

    network_id = public_id(seed)
    if runtime.holds_membership() and runtime.membership_problem() is None:
        raise MembershipError("The network is already initialised.")
    stored_network = _stored_text(runtime, NETWORK_PUBLIC_FILE)
    stored_admin = _stored_text(runtime, ADMIN_ID_FILE)
    if stored_network not in (None, network_id) or stored_admin not in (None, runtime.node_id):
        raise MembershipError(
            f"The membership files of this node name another network or admin than its "
            f"{NETWORK_KEY_FILE}. Join that network again with a new invite, or move "
            f"{NETWORK_KEY_FILE} out of the key directory to create a new network."
        )
    certificate = issue_certificate(
        network_seed=seed,
        node=runtime.node_id,
        application=runtime.application,
        permissions=tuple(sorted(runtime.configured_permissions)),
        tenant=None,
        ttl_seconds=certificate_ttl(runtime, runtime.config.roles),
        now=runtime.now(),
    )
    runtime.network_id = network_id
    runtime.verify(certificate)
    _backup_membership(runtime)
    _adopt_certificate(runtime, network_id, certificate, runtime.node_id)
    logger.info(
        "signed a new admin certificate for node %s in network %s", runtime.node_id, network_id
    )
    return {"network": network_id, "node": runtime.node_id, "resigned": True}


def set_roles(app: Any) -> dict[str, Any]:
    """Issue the admin's own certificate again with the roles of its configuration.

    Only the admin node can do this, and the roles must keep ``admin``. The application and
    the tenant of the current certificate stay. When the roles are the roles of the current
    certificate, nothing changes. The admin changes the roles of a member with ``grant_roles``.
    """

    runtime = _runtime(app)
    if not (runtime.key_dir / NETWORK_KEY_FILE).is_file():
        raise MembershipError("This node is not the network admin.")
    if ADMIN not in runtime.configured_permissions:
        raise MembershipError("network roles requires the admin permission in Network(roles=...)")
    seed = _network_seed(runtime)
    network_id = public_id(seed)
    current = Certificate.from_json(read_private_text(runtime.key_dir / CERTIFICATE_FILE))
    permissions = tuple(sorted(runtime.configured_permissions))
    if permissions == current.permissions:
        return _roles_receipt(network_id, current, changed=False)
    certificate = issue_certificate(
        network_seed=seed,
        node=runtime.node_id,
        application=current.application,
        permissions=permissions,
        tenant=current.tenant,
        ttl_seconds=certificate_ttl(runtime, runtime.config.roles),
        now=runtime.now(),
    )
    _adopt_certificate(runtime, network_id, certificate)
    return _roles_receipt(network_id, certificate, changed=True)


def _roles_receipt(network_id: str, certificate: Certificate, *, changed: bool) -> dict[str, Any]:
    return {
        "network": network_id,
        "node": certificate.node,
        "permissions": list(certificate.permissions),
        "expires_at": certificate.expires_at,
        "changed": changed,
    }


def certificate_ttl(runtime: "NetworkRuntime", names: Sequence[str]) -> float:
    """The lifetime of a certificate that grants ``names``: the shortest lifetime of its names.

    A name without an entry in ``Network.role_certificate_ttl_seconds`` takes
    ``Network.certificate_ttl_seconds``, so a role grants a longer lifetime only when every
    granted name allows it.
    """

    config = runtime.config
    return min(
        (
            config.role_certificate_ttl_seconds.get(name, config.certificate_ttl_seconds)
            for name in names
        ),
        default=config.certificate_ttl_seconds,
    )


def _grant_permissions(
    runtime: "NetworkRuntime", application: str, names: Sequence[str], *, label: str
) -> tuple[str, ...]:
    """The certificate permissions of a grant: expanded for this application, names otherwise."""

    try:
        if application == runtime.application:
            return runtime.access.expand(names, label=label)
        return tuple(sorted({validate_permission_name(name, label) for name in names}))
    except AccessError as error:
        raise MembershipError(str(error)) from error


def resolve_grant(
    runtime: "NetworkRuntime", application: str, names: Sequence[str]
) -> ResolvedGrant:
    """What a stored grant gives now. This node cannot read the names of another application."""

    if application == runtime.application:
        return runtime.access.resolve(names)
    kept = tuple(sorted(set(names)))
    return ResolvedGrant(names=kept, permissions=kept)


def _no_permission_error(grant: ResolvedGrant) -> MembershipError:
    causes = []
    if grant.undeclared:
        names = ", ".join(repr(name) for name in grant.undeclared)
        causes.append(f"this application does not declare {names}")
    for permission, missing in grant.withheld.items():
        causes.append(f"permission {permission!r} needs {', '.join(missing)}")
    return MembershipError(
        f"The grant of the node gives no permission: {'; '.join(causes)}. "
        "Change it on the admin node with 'stackemic network grant'."
    )


def create_invite(
    app: Any,
    *,
    roles: Sequence[str],
    tenant: str | None = None,
    ttl_seconds: float | None = None,
    application: str | None = None,
    labels: Sequence[str] = (),
) -> InviteTicket:
    runtime = _runtime(app)
    _network_seed(runtime)
    validated_labels = validate_labels(list(labels), "invite labels")
    names = tuple(sorted(set(roles)))
    if not names:
        raise MembershipError("invite roles must name at least one role or permission.")
    _grant_permissions(runtime, application or runtime.application, names, label="invite roles")
    ttl = runtime.config.invite_ttl_seconds if ttl_seconds is None else float(ttl_seconds)
    if ttl <= 0:
        raise MembershipError("invite ttl must be > 0.")
    secret = os.urandom(32)
    now = runtime.now()
    with runtime.session() as session:
        session.execute(
            NETWORK_INVITES_TABLE.insert().values(
                id=str(uuid.uuid4()),
                secret_sha256=secret_digest(secret),
                roles=json.dumps(list(names)),
                tenant=tenant,
                application=application or runtime.application,
                labels=json.dumps(list(validated_labels)),
                expires_at=now + ttl,
                created_at=now,
            )
        )
        session.commit()
    assert runtime.network_id is not None
    return InviteTicket(runtime.network_id, local_address(runtime), secret)


async def serve_join(runtime: "NetworkRuntime", connection: PeerConnection) -> None:
    """Serve exactly one ``join.request`` on a join connection, then close it."""

    registry = OperationRegistry()

    async def handle(session: PeerSession, body: dict[str, Any]) -> Mapping[str, Any]:
        return await _handle_join(runtime, connection, body)

    registry.register("join.request", handle, before_hello=True)
    session = PeerSession(connection, connection.remote_node_id, dialer=connection.remote_node_id)

    async def close() -> None:
        await connection.close(CLOSE_NORMAL, "join ended")

    try:
        async with asyncio.timeout(JOIN_TIMEOUT_SECONDS):
            await serve_connection(
                session,
                registry,
                max_bytes=runtime.config.max_message_bytes,
                on_unauthorized=close,
                light_stream_budget=runtime.config.light_stream_budget,
                clock=runtime.now,
            )
    except asyncio.TimeoutError:
        pass
    finally:
        await connection.close(CLOSE_NORMAL, "join ended")


async def _handle_join(
    runtime: "NetworkRuntime", connection: PeerConnection, body: dict[str, Any]
) -> Mapping[str, Any]:
    """Claim the invite and issue the certificate in a worker thread; learn the node on the loop."""

    address, application, certificate, members, member, labels = await asyncio.to_thread(
        _claim_invite, runtime, connection, body
    )
    if member == "full":
        runtime.peers.learn(address, application=application, permissions=certificate.permissions)
    assert runtime.network_id is not None
    return {
        "certificate": certificate.to_json(),
        "network_public": runtime.network_id,
        "admin_id": runtime.admin_id,
        "members": members,
        "labels": labels,
    }


def _claim_invite(
    runtime: "NetworkRuntime", connection: PeerConnection, body: dict[str, Any]
) -> tuple[PeerAddress, str, Certificate, list[dict[str, Any]], str, list[str]]:
    """Claim the invite of a join request and issue its certificate. It blocks on the database."""

    seed = _network_seed(runtime)
    node = connection.remote_node_id
    try:
        digest = secret_digest(_unb64(str(body.get("secret", ""))))
        address = PeerAddress.from_dict(body.get("address") or {})
    except NetworkError as error:
        raise MembershipError("join request is malformed.") from error
    application = body.get("application")
    member = body.get("member")
    if (
        address.node_id != node
        or not isinstance(application, str)
        or member not in ("full", "light")
    ):
        raise MembershipError("join request is malformed.")
    revoked_nodes, _ = runtime.revocations()
    if node in revoked_nodes:
        raise runtime.revoked_error(node)
    now = runtime.now()
    with runtime.session() as session:
        invite = (
            session.execute(
                select(NETWORK_INVITES_TABLE).where(NETWORK_INVITES_TABLE.c.secret_sha256 == digest)
            )
            .mappings()
            .first()
        )
        if invite is None or invite["used_at"] is not None or invite["expires_at"] <= now:
            raise MembershipError("invite is invalid, used, or expired.")
        if application != invite["application"]:
            raise MembershipError("invite is for another application.")
        claimed = session.execute(
            update(NETWORK_INVITES_TABLE)
            .where(
                NETWORK_INVITES_TABLE.c.id == invite["id"],
                NETWORK_INVITES_TABLE.c.used_at.is_(None),
            )
            .values(used_at=now, used_by_node=node)
        )
        if claimed.rowcount != 1:
            raise MembershipError("invite is invalid, used, or expired.")
        names = tuple(json.loads(invite["roles"]))
        permissions = _grant_permissions(
            runtime, invite["application"], names, label="invite roles"
        )
        certificate = issue_certificate(
            network_seed=seed,
            node=node,
            application=invite["application"],
            permissions=permissions,
            tenant=invite["tenant"],
            ttl_seconds=certificate_ttl(runtime, names),
            now=now,
        )
        session.execute(delete(NETWORK_GRANTS_TABLE).where(NETWORK_GRANTS_TABLE.c.node_id == node))
        session.execute(
            NETWORK_GRANTS_TABLE.insert().values(
                node_id=node,
                application=invite["application"],
                roles=json.dumps(list(names)),
                updated_at=now,
                member=member,
                labels=invite["labels"],
                issued_at=certificate.issued_at,
                expires_at=certificate.expires_at,
            )
        )
        runtime.peers.store_certificate(session, certificate)
        session.commit()
    members = runtime.peers.member_rows()
    if member == "full" and all(row["node_id"] != node for row in members):
        # The loop writes the address-book row of the new node; the answer lists it already.
        members.append({"node_id": node, "address": address.to_dict(), "application": application})
    return address, application, certificate, members, member, json.loads(invite["labels"])


async def join(app: Any, ticket: InviteTicket) -> Certificate:
    """Join the network named by ``ticket`` and persist the issued certificate."""

    runtime = _runtime(app)
    config = runtime.config
    endpoint = await config.transport.bind(
        secret_key=runtime.node_seed, alpns=[PEER_ALPN, JOIN_ALPN]
    )
    try:
        connection = await endpoint.connect(ticket.admin, JOIN_ALPN)
        try:
            answer = await request(
                connection,
                "join.request",
                {
                    "secret": _b64(ticket.secret),
                    "application": runtime.application,
                    "address": endpoint.address().to_dict(),
                    "member": "full",
                },
                max_bytes=config.max_message_bytes,
                timeout=config.rpc_timeout_seconds,
            )
        except PeerCallError as error:
            raise MembershipError(error.message) from error
        finally:
            await connection.close(CLOSE_NORMAL, "join done")
        certificate = Certificate.from_json(str(answer.get("certificate", "")))
        if answer.get("network_public") != ticket.network or certificate.node != runtime.node_id:
            raise MembershipError("join answer does not match the invite.")
        # The invite ticket names the admin. A join answer that names another node is forged.
        if answer.get("admin_id") != ticket.admin.node_id or not valid_node_id(
            answer.get("admin_id")
        ):
            raise MembershipError("join answer names an admin other than the invite.")
        verify_certificate(
            certificate,
            network=ticket.network,
            now=runtime.now(),
            max_clock_drift_seconds=config.max_clock_drift_seconds,
            revoked_nodes=frozenset(),
            superseded_before={},
        )
    finally:
        await endpoint.close()
    await asyncio.to_thread(_store_join, runtime, ticket, certificate, answer)
    return certificate


def _store_join(
    runtime: "NetworkRuntime", ticket: InviteTicket, certificate: Certificate, answer: Any
) -> None:
    """Write the membership files and the address book of a join. It blocks on the database."""

    previous = _stored_text(runtime, NETWORK_PUBLIC_FILE)
    if previous not in (None, ticket.network):
        logger.warning(
            "node %s joins network %s and still holds the data of network %s: its shared rows, "
            "files, and vectors go to the new network. Run stackemic network leave before the "
            "join to keep the networks apart",
            runtime.node_id,
            ticket.network,
            previous,
        )
    _backup_membership(runtime)
    _store_membership(runtime, ticket.network, certificate, ticket.admin.node_id)
    runtime.peers.learn(ticket.admin)
    for member in answer.get("members") or ():
        try:
            peer = PeerAddress.from_dict(member.get("address") or {})
        except NetworkError:
            continue
        if peer.node_id != runtime.node_id:
            runtime.peers.learn(
                peer,
                application=member.get("application"),
            )


async def leave(app: Any, *, discard_data: bool = False) -> dict[str, Any]:
    """Remove the membership of this node, and keep its node key and its database.

    The node must be stopped, and it cannot be the admin. A node sends every shared row, file, and
    vector to the network that it joins next, so a leave refuses while the node holds any.
    ``discard_data=True`` deletes them, after a backup of the database. The backup does not hold
    the files and the blobs.
    """

    runtime = _runtime(app)
    if runtime.state != "stopped":
        raise MembershipError(
            "This process runs the node. Stop it before the node leaves its network."
        )
    if (runtime.key_dir / NETWORK_KEY_FILE).exists():
        raise MembershipError(
            "This node is the network admin: it holds the network key, and the members cannot "
            "renew without it. The admin cannot leave its network."
        )
    if not runtime.holds_membership():
        raise MembershipError("This node has not joined a network.")
    # Imported here: they load the runtime service, which an application on a network does not need.
    from stackemic.databases.backups import create_backup, default_backup_directory
    from stackemic.runtime.application_service.fence import (
        ApplicationFenceError,
        application_fence,
    )
    from stackemic.runtime.services.schema_management.target import sqlite_database_path

    from . import leaving

    database = sqlite_database_path(app)
    assert database is not None  # a node network needs a file-backed database
    with ExitStack() as held:
        try:
            held.enter_context(application_fence(str(app.name), [database], role="network leave"))
        except ApplicationFenceError as error:
            raise MembershipError(f"{error} before the node leaves its network.") from error
        data = await leaving.shared_data(runtime)
        discarded = data.counts()
        if discarded and not discard_data:
            raise MembershipError(
                f"This node holds shared data: {leaving.describe(discarded)}. The next network "
                "that it joins would receive it. Give the node a new database, or delete the "
                "shared data with --discard-data (discard_data=True)."
            )
        backup = None
        if discarded:
            backup = await asyncio.to_thread(
                create_backup, database, default_backup_directory(database)
            )
        network_id = _stored_text(runtime, NETWORK_PUBLIC_FILE)
        admin_id = _stored_text(runtime, ADMIN_ID_FILE)
        await leaving.clear(runtime, data)
        kept = _backup_membership(runtime)
        # The certificate goes first: without it, a stop in between leaves no usable membership.
        for name in (CERTIFICATE_FILE, NETWORK_PUBLIC_FILE, ADMIN_ID_FILE):
            (runtime.key_dir / name).unlink(missing_ok=True)
        runtime.forget_membership()
    logger.info("node %s left network %s", runtime.node_id, network_id)
    return {
        "node": runtime.node_id,
        "network": network_id,
        "admin": admin_id,
        "discarded": discarded,
        "database_backup": None if backup is None else str(backup.path),
        "membership_backup": None if kept is None else str(kept),
    }


def _node_is_known(session: Any, node_id: str) -> bool:
    """Whether the admin has met ``node_id``: in its address book, certificates, or invites."""

    return any(
        session.execute(select(column).where(column == node_id).limit(1)).first() is not None
        for column in (
            NETWORK_NODES_TABLE.c.node_id,
            NETWORK_CERTIFICATES_TABLE.c.node_id,
            NETWORK_INVITES_TABLE.c.used_by_node,
        )
    )


def revoke(
    app: Any, node_id: str, reason: str | None = None, *, force: bool = False
) -> dict[str, Any]:
    """Revoke ``node_id``. A node the admin never met needs ``force=True``, so a typo fails."""

    runtime = _runtime(app)
    _network_seed(runtime)
    if not valid_node_id(node_id):
        raise MembershipError(
            f"Node ID {node_id!r} is not a node ID: it must be 64 lowercase hexadecimal characters."
        )
    if node_id == runtime.node_id:
        raise MembershipError("The admin node cannot revoke itself.")
    if not force:
        with runtime.session() as session:
            known = _node_is_known(session, node_id)
        if not known:
            raise MembershipError(
                f"Node {node_id} is not in the address book, the certificate table, or a "
                "used invite of this admin. Check the ID, or revoke it anyway with --force "
                "(force=True)."
            )
    receipt = {
        "id": str(uuid.uuid4()),
        "node_id": node_id,
        "reason": reason,
        "revoked_at": runtime.now(),
    }
    with runtime.session() as session:
        write_framework_row(
            session, NETWORK_REVOCATIONS_TABLE.name, {"issued_before": None, **receipt}
        )
        session.commit()
    runtime.note_revocation({"issued_before": None, **receipt})
    return receipt


def grant_roles(
    app: Any,
    node_id: str,
    roles: Sequence[str] | None = None,
    *,
    add: Sequence[str] = (),
    remove: Sequence[str] = (),
) -> dict[str, Any]:
    """Change the grant of ``node_id``: ``roles`` replaces it, ``add`` and ``remove`` edit it.

    The older certificates of the node stop working when its peers read the cut-off, and the node
    renews. ``roles`` always writes a cut-off, also for the same names. ``add`` and ``remove``
    write nothing when they change nothing.
    """

    runtime = _runtime(app)
    _network_seed(runtime)
    if not valid_node_id(node_id):
        raise MembershipError(
            f"Node ID {node_id!r} is not a node ID: it must be 64 lowercase hexadecimal characters."
        )
    if node_id == runtime.node_id:
        raise MembershipError(
            "The admin changes its own roles in Network(roles=...) and with 'stackemic network roles'."
        )
    if roles is not None and (add or remove):
        raise MembershipError("roles replaces the full grant: do not use it with add or remove.")
    if not (roles or add or remove):
        raise MembershipError("A grant change must name at least one name: roles, add, or remove.")
    nodes, _ = runtime.revocations()
    if node_id in nodes:
        raise runtime.revoked_error(node_id)
    # The read and the write are one transaction, so two changes at the same time are both kept.
    with runtime.boundary() as session:
        grant = (
            session.execute(
                select(NETWORK_GRANTS_TABLE).where(NETWORK_GRANTS_TABLE.c.node_id == node_id)
            )
            .mappings()
            .first()
        )
        if grant is None:
            raise MembershipError(
                f"This admin holds no grant for node {node_id}: it never joined through this admin."
            )
        application = grant["application"]
        stored = tuple(json.loads(grant["roles"]))
        if roles is not None:
            names = tuple(sorted(set(roles)))
            permissions = _grant_permissions(runtime, application, names, label="granted roles")
        else:
            names = _changed_names(runtime, application, stored, add=add, remove=remove)
            permissions = resolve_grant(runtime, application, names).permissions
        changed = roles is not None or set(names) != set(stored)
        now = runtime.now()
        if changed:
            session.execute(
                update(NETWORK_GRANTS_TABLE)
                .where(NETWORK_GRANTS_TABLE.c.node_id == node_id)
                .values(roles=json.dumps(list(names)), updated_at=now)
            )
            row = {
                "id": str(uuid.uuid4()),
                "node_id": node_id,
                "issued_before": now,
                "reason": "roles changed",
                "revoked_at": now,
            }
            write_framework_row(session, NETWORK_REVOCATIONS_TABLE.name, row)
    if changed:
        runtime.note_revocation(row)
    return {
        "node": node_id,
        "roles": list(names),
        "permissions": list(permissions),
        "changed": changed,
        "issued_before": now if changed else None,
    }


def _changed_names(
    runtime: "NetworkRuntime",
    application: str,
    stored: Sequence[str],
    *,
    add: Sequence[str],
    remove: Sequence[str],
) -> tuple[str, ...]:
    """The names of a grant after ``add`` and ``remove``. Refuses a change that gives less than
    it says: an unknown or absent name, or a permission whose requirement the grant would miss.

    A stored name that the access model no longer declares stays until ``remove`` names it.
    """

    both = sorted(set(add) & set(remove))
    if both:
        raise MembershipError(f"The change both adds and removes {both[0]!r}.")
    own = application == runtime.application
    for name in sorted(set(add)):
        if not own:
            _grant_permissions(runtime, application, (name,), label="added names")
        elif name not in runtime.access.names:
            raise MembershipError(
                f"added names contain {name!r}, which this application does not declare. "
                f"Known names: {', '.join(sorted(runtime.access.names))}"
            )
    names = tuple(sorted((set(stored) | set(add)) - set(remove)))
    for name in sorted(set(remove)):
        # A role that stays would still give the permission, so the removal would change nothing.
        sources = [role for role in names if own and name in runtime.access.roles.get(role, ())]
        if sources:
            raise MembershipError(
                f"The grant would still give {name!r}: {name!r} comes from the role "
                f"{', '.join(sources)}. Remove the role and add the permissions to keep."
            )
        if name not in stored:
            raise MembershipError(
                f"The grant does not hold {name!r}. It names: {', '.join(sorted(stored))}."
            )
    if not names:
        raise MembershipError(
            "The grant would be empty. To end the membership, use 'stackemic network revoke'."
        )
    before = resolve_grant(runtime, application, stored)
    after = resolve_grant(runtime, application, names)
    for permission, missing in after.withheld.items():
        if permission not in before.withheld:
            raise MembershipError(
                f"granted roles: permission {permission!r} needs {', '.join(missing)}"
            )
    if not after.permissions:
        raise _no_permission_error(after)
    return names


# ---- renewal ------------------------------------------------------------


async def _on_renew(
    runtime: "NetworkRuntime", session: PeerSession, body: dict[str, Any]
) -> Mapping[str, Any]:
    seed = _network_seed(runtime)
    current = session.certificate
    if current is None:
        raise MembershipError("hello is required.")
    nodes, _ = runtime.revocations()
    if current.node in nodes:
        raise runtime.revoked_error(current.node)
    grant, issue_time = await asyncio.to_thread(_read_grant, runtime, current.node)
    if grant is None:
        raise MembershipError(
            "This admin holds no grant for the node: it joins again with a new invite."
        )
    resolved = resolve_grant(runtime, grant["application"], json.loads(grant["roles"]))
    runtime.report_ignored_names(current.node, resolved)
    if not resolved.permissions:
        raise _no_permission_error(resolved)
    renewed = issue_certificate(
        network_seed=seed,
        node=current.node,
        application=current.application,
        permissions=resolved.permissions,
        tenant=current.tenant,
        ttl_seconds=certificate_ttl(runtime, resolved.names),
        now=issue_time,
    )
    await asyncio.to_thread(_record_issue, runtime, current.node, renewed)
    # Without this, the admin refuses the pulls of the member until the next heartbeat brings the
    # certificate back, and each refusal makes the member renew again. A light member sends no
    # heartbeat, so its session would stay refused.
    runtime.peers.take_certificate(renewed)
    return {"certificate": renewed.to_json()}


def _record_issue(runtime: "NetworkRuntime", node_id: str, certificate: Certificate) -> None:
    """Keep the times of the certificate that the admin issued last on the grant of the node."""

    with runtime.session() as session:
        session.execute(
            update(NETWORK_GRANTS_TABLE)
            .where(NETWORK_GRANTS_TABLE.c.node_id == node_id)
            .values(issued_at=certificate.issued_at, expires_at=certificate.expires_at)
        )
        session.commit()


def light_members(runtime: "NetworkRuntime") -> tuple[LightMemberView, ...]:
    """The light members that this admin admitted, online or not, with their revoked state."""

    if not is_admin(runtime):
        raise MembershipError("Only the admin lists the light members.")
    revoked, _ = runtime.revocations()
    with runtime.session() as session:
        rows = (
            session.execute(
                select(NETWORK_GRANTS_TABLE)
                .where(NETWORK_GRANTS_TABLE.c.member == "light")
                .order_by(NETWORK_GRANTS_TABLE.c.node_id)
            )
            .mappings()
            .all()
        )
    return tuple(
        LightMemberView(
            node_id=row["node_id"],
            application=row["application"],
            roles=tuple(json.loads(row["roles"])),
            labels=tuple(json.loads(row["labels"])),
            issued_at=row["issued_at"],
            expires_at=row["expires_at"],
            revoked=row["node_id"] in revoked,
        )
        for row in rows
    )


def _read_grant(runtime: "NetworkRuntime", node_id: str) -> tuple[Mapping[str, Any] | None, float]:
    """The grant of ``node_id``, and the issue time of a certificate that holds this grant.

    ``grant_roles`` takes the time of its cut-off in a write transaction. This read is a write
    transaction too, so each change is either in the grant, or has a cut-off after the issue time.
    """

    with runtime.boundary() as session:
        # A certificate rounds its issue time up to a whole millisecond. One millisecond less keeps
        # it before the cut-off of a change that follows at once.
        issue_time = runtime.now() - 0.001
        row = (
            session.execute(
                select(NETWORK_GRANTS_TABLE).where(NETWORK_GRANTS_TABLE.c.node_id == node_id)
            )
            .mappings()
            .first()
        )
        cutoff = session.execute(
            select(func.max(NETWORK_REVOCATIONS_TABLE.c.issued_before)).where(
                NETWORK_REVOCATIONS_TABLE.c.node_id == node_id
            )
        ).scalar_one()
    if cutoff is not None:
        issue_time = max(issue_time, cutoff)
    return None if row is None else dict(row), issue_time


def register_admin_operations(runtime: "NetworkRuntime") -> None:
    for name in runtime.config.role_certificate_ttl_seconds:
        if name not in runtime.access.roles:
            raise NetworkConfigError(
                f"network.role_certificate_ttl_seconds names {name!r}, "
                "which is not a role of the access model"
            )
    if not is_admin(runtime):
        return

    async def renew(session: PeerSession, body: dict[str, Any]) -> Mapping[str, Any]:
        return await _on_renew(runtime, session, body)

    async def revocations(session: PeerSession, body: dict[str, Any]) -> Mapping[str, Any]:
        return {"revoked": sorted(runtime.revocations()[0])}

    runtime.registry.register("network.renew", renew)
    runtime.registry.register("network.revocations", revocations)


async def renew_if_due(runtime: "NetworkRuntime") -> bool:
    """Replace the local certificate when it expires within ``renew_before_seconds``."""

    certificate = runtime.certificate
    assert certificate is not None and runtime.network_id is not None
    config = runtime.config
    now = runtime.now()
    due = certificate.expires_at - now < config.renew_before_seconds or runtime.renewal_requested
    if not due:
        return False
    if is_admin(runtime):
        renewed = issue_certificate(
            network_seed=_network_seed(runtime),
            node=runtime.node_id,
            application=certificate.application,
            permissions=tuple(sorted(runtime.configured_permissions)),
            tenant=certificate.tenant,
            ttl_seconds=certificate_ttl(runtime, config.roles),
            now=now,
        )
    else:
        # The renewal goes to the session of the node in admin.id, whatever roles a node reports.
        try:
            admin = await runtime.peers.connect(runtime.admin_id)
            if admin.certificate is None:
                return False
            answer = await request(
                admin.connection,
                "network.renew",
                {},
                max_bytes=config.max_message_bytes,
                timeout=config.rpc_timeout_seconds,
            )
            renewed = Certificate.from_json(str(answer.get("certificate", "")))
            await asyncio.to_thread(runtime.verify, renewed)
        except PeerUnavailableError:
            return False
        except NetworkError as error:
            if error.code == PeerRevokedError.code:
                runtime.record_revocation_refusal(runtime.admin_id, str(error))
            runtime.report_renewal_failure(str(error))
            return False
        if renewed.node != runtime.node_id:
            return False
    await asyncio.to_thread(_adopt_certificate, runtime, runtime.network_id, renewed)
    runtime.renewal_done()
    return True


__all__ = [
    "create_invite",
    "grant_roles",
    "init_network",
    "is_admin",
    "join",
    "leave",
    "register_admin_operations",
    "renew_if_due",
    "resolve_grant",
    "revoke",
    "serve_join",
    "set_roles",
]
