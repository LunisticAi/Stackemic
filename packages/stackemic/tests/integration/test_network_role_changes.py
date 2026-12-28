"""A role change reaches every peer: the cut-off supersedes the old certificate, the member renews."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("cryptography")

from stackemic import GET, BaseModel, Stack
from stackemic.access import Access
from stackemic.mesh import (
    Certificate,
    CertificateSupersededError,
    LocalNetwork,
    MembershipError,
    PeerCallError,
)
from stackemic.mesh.errors import NetworkConfigError
from stackemic.mesh.identity import CERTIFICATE_FILE, read_private_text
from stackemic.mesh.schema import NETWORK_GRANTS_TABLE
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.network import membership, rpc
from stackemic.tooling.commands.network import _members

from ._network_helpers import (
    eventually,
    make_app,
    make_network,
    start_node,
    state_of,
    stop_node,
)

ACCESS = Access(
    permissions=("client", "reports"),
    roles={"viewer": ("client",), "editor": ("client", "reports")},
)


class Reports(Stack(BaseModel)):
    __tablename__ = "role_change_reports"

    @GET("read", permissions=["reports"])
    async def read(self):
        return {"read": True}


@pytest.fixture
def local() -> LocalNetwork:
    return LocalNetwork()


def node_app(tmp_path: Path, local: LocalNetwork, name: str, roles, **options):
    app = make_app(
        tmp_path,
        name,
        app_name="role-app",
        stacks=[Reports],
        network=make_network(
            local,
            roles=roles,
            expose=(Reports.read,),
            data_permissions=("admin", "client"),
            claim_permissions=(),
            **options,
        ),
        access=ACCESS,
    )
    initialize_managed_schema_if_needed(app)
    return app


def certificate_of(app) -> Certificate:
    return Certificate.from_json(read_private_text(app.network.key_dir / CERTIFICATE_FILE))


def session_to(app, node_id: str):
    return {s.node_id: s for s in app.network.peers.sessions()}.get(node_id)


async def call_read(caller, target) -> str:
    """ "ok", or the code of the refusal."""

    try:
        await caller.network.api.call(target.network.node_id, Reports.read, {})
    except PeerCallError as error:
        return error.code
    except Exception as error:  # a peer without a session
        return type(error).__name__
    return "ok"


async def build_cluster(tmp_path: Path, local: LocalNetwork, role: str = "viewer"):
    """An admin, the member ``m`` with ``role``, and a peer ``b``; all started and connected."""

    admin = node_app(tmp_path, local, "admin", ("admin",))
    membership.init_network(admin)
    await start_node(admin)
    members = []
    for name in ("m", "b"):
        app = node_app(tmp_path, local, name, ("client",))
        await membership.join(app, membership.create_invite(admin, roles=(role,), tenant=None))
        members.append(app)
    m, b = members
    for app in (m, b):
        await start_node(app)
    await eventually(lambda: state_of(m, b.network.node_id) == "connected", timeout=15)
    await eventually(lambda: state_of(b, m.network.node_id) == "connected", timeout=15)
    await eventually(lambda: state_of(admin, m.network.node_id) == "connected", timeout=15)
    return admin, m, b


async def stop_all(*apps) -> None:
    for app in apps:
        await stop_node(app)


@pytest.fixture
def no_renewal(monkeypatch):
    """Stop the members from renewing by themselves; return the real renewal."""

    original = membership.renew_if_due

    async def never(runtime):
        return False

    monkeypatch.setattr(membership, "renew_if_due", never)
    return original


async def test_a_peer_refuses_a_hello_with_a_superseded_certificate(tmp_path, local):
    admin, m, b = await build_cluster(tmp_path, local)
    try:
        old = certificate_of(m)
        membership.grant_roles(admin, m.network.node_id, ["editor"])
        await eventually(lambda: m.network.node_id in b.network.revocations()[1], timeout=15)
        with pytest.raises(CertificateSupersededError):
            b.network.verify(old)
        b.network.verify(old, allow_superseded=True)
        body = {"certificate": old.to_json()}
        connection = SimpleNamespace(remote_node_id=m.network.node_id)
        with pytest.raises(CertificateSupersededError):
            b.network.peers._verify_hello(connection, body)
    finally:
        await stop_all(m, b, admin)


async def test_a_peer_closes_the_session_of_a_superseded_certificate_after_the_cutoff_arrives(
    tmp_path, local, no_renewal
):
    admin, m, b = await build_cluster(tmp_path, local)
    try:
        assert session_to(b, m.network.node_id) is not None
        membership.grant_roles(admin, m.network.node_id, ["editor"])
        await eventually(lambda: session_to(b, m.network.node_id) is None, timeout=15)
        await asyncio.sleep(0.5)
        assert session_to(b, m.network.node_id) is None
    finally:
        await stop_all(m, b, admin)


async def test_the_admin_accepts_a_superseded_certificate_only_for_renewal(
    tmp_path, local, no_renewal
):
    admin, m, b = await build_cluster(tmp_path, local)
    try:
        membership.grant_roles(admin, m.network.node_id, ["editor"])
        await admin.network.revocations_changed()
        await eventually(
            lambda: (s := session_to(admin, m.network.node_id)) is not None and s.renewal_only,
            timeout=15,
        )
        config = admin.network.config
        connection = session_to(m, admin.network.node_id)
        if connection is None:
            connection = await m.network.peers.connect(admin.network.node_id)
        with pytest.raises(PeerCallError) as refused:
            await rpc.request(
                connection.connection,
                "network.view",
                {},
                max_bytes=config.max_message_bytes,
                timeout=15.0,
            )
        assert refused.value.code == "certificate_superseded"
        answer = await rpc.request(
            connection.connection,
            "network.renew",
            {},
            max_bytes=config.max_message_bytes,
            timeout=15.0,
        )
        assert Certificate.from_json(answer["certificate"]).permissions == ("client", "reports")
    finally:
        await stop_all(m, b, admin)


async def test_a_newer_gossiped_certificate_ends_renewal_only_mode(tmp_path, local, no_renewal):
    admin, m, b = await build_cluster(tmp_path, local)
    try:
        membership.grant_roles(admin, m.network.node_id, ["editor"])
        await admin.network.revocations_changed()
        await eventually(
            lambda: (s := session_to(admin, m.network.node_id)) is not None and s.renewal_only,
            timeout=15,
        )
        m.network.request_renewal()
        assert await no_renewal(m.network)
        await eventually(
            lambda: (s := session_to(admin, m.network.node_id)) is not None and not s.renewal_only,
            timeout=15,
        )
    finally:
        await stop_all(m, b, admin)


async def test_an_added_permission_works_on_every_peer_after_the_member_renews(tmp_path, local):
    admin, m, b = await build_cluster(tmp_path, local, role="viewer")
    try:
        assert await call_read(m, b) == "permission_denied"
        # This loop served the call above, so the admin command writes in a thread.
        await asyncio.to_thread(membership.grant_roles, admin, m.network.node_id, ["editor"])
        await admin.network.revocations_changed()

        async def allowed() -> bool:
            return await call_read(m, b) == "ok"

        deadline = time.monotonic() + 30
        while not await allowed():
            assert time.monotonic() < deadline, "the new permission never reached the peer"
            await asyncio.sleep(0.1)
    finally:
        await stop_all(m, b, admin)


async def test_a_removed_permission_is_refused_within_the_revocation_time(tmp_path, local):
    admin, m, b = await build_cluster(tmp_path, local, role="editor")
    try:
        assert await call_read(m, b) == "ok"
        # This loop served the call above, so the admin command writes in a thread.
        await asyncio.to_thread(membership.grant_roles, admin, m.network.node_id, ["viewer"])
        await admin.network.revocations_changed()
        config = b.network.config
        bound = config.sync_interval_seconds + 2 * config.heartbeat_interval_seconds + 10

        deadline = time.monotonic() + bound
        while await call_read(m, b) == "ok":
            assert time.monotonic() < deadline, "the removed permission still works"
            await asyncio.sleep(0.05)
        assert await call_read(m, b) != "ok"
    finally:
        await stop_all(m, b, admin)


async def test_an_offline_member_gets_its_new_certificate_when_it_reconnects(tmp_path, local):
    admin, m, b = await build_cluster(tmp_path, local, role="viewer")
    old = certificate_of(m)
    await stop_node(m)
    try:
        membership.grant_roles(admin, m.network.node_id, ["editor"])
        await admin.network.revocations_changed()
        m = node_app(tmp_path, local, "m", ("client",))
        await start_node(m)
        await eventually(lambda: certificate_of(m).permissions == ("client", "reports"), timeout=30)
        assert certificate_of(m).issued_at > old.issued_at
    finally:
        await stop_all(m, b, admin)


async def test_a_member_with_an_old_certificate_file_cannot_call_a_peer(
    tmp_path, local, no_renewal
):
    admin, m, b = await build_cluster(tmp_path, local, role="viewer")
    old_text = read_private_text(m.network.key_dir / CERTIFICATE_FILE)
    await stop_node(m)
    try:
        membership.grant_roles(admin, m.network.node_id, ["editor"])
        await admin.network.revocations_changed()
        await eventually(lambda: m.network.node_id in b.network.revocations()[1], timeout=15)
        m = node_app(tmp_path, local, "m", ("client",))
        assert read_private_text(m.network.key_dir / CERTIFICATE_FILE) == old_text
        await start_node(m)
        await asyncio.sleep(1.0)
        assert session_to(b, m.network.node_id) is None
        assert await call_read(m, b) != "ok"
        # The member renews with the admin, and then the call runs.
        m.network.request_renewal()
        assert await no_renewal(m.network)
        assert certificate_of(m).permissions == ("client", "reports")
    finally:
        await stop_all(m, b, admin)


async def build_pair(tmp_path: Path, local: LocalNetwork, role: str = "viewer"):
    """An admin and the member ``m`` with ``role``: no other node can tell ``m`` about a change."""

    admin = node_app(tmp_path, local, "admin", ("admin",))
    membership.init_network(admin)
    await start_node(admin)
    m = node_app(tmp_path, local, "m", ("client",))
    await membership.join(m, membership.create_invite(admin, roles=(role,), tenant=None))
    await start_node(m)
    await eventually(lambda: state_of(m, admin.network.node_id) == "connected", timeout=15)
    await eventually(lambda: state_of(admin, m.network.node_id) == "connected", timeout=15)
    return admin, m


def renews_on(admin, m, permissions: tuple[str, ...]) -> bool:
    """Whether ``m`` holds ``permissions`` and the admin serves its session in full again."""

    session = session_to(admin, m.network.node_id)
    return (
        certificate_of(m).permissions == permissions
        and session is not None
        and not session.renewal_only
    )


async def test_a_member_renews_when_the_admin_refuses_its_pull(tmp_path, local):
    admin, m = await build_pair(tmp_path, local)
    try:
        # Nothing here gives the loop back, so the admin limits the session to renewal before it
        # can serve a pull of the cut-off.
        for role in ("viewer", "editor"):
            membership.grant_roles(admin, m.network.node_id, [role])
        await admin.network.peers.close_revoked()
        assert session_to(admin, m.network.node_id).renewal_only
        await eventually(lambda: renews_on(admin, m, ("client", "reports")), timeout=30)
        # The member reads the cut-offs, and it does not renew again without a reason.
        await eventually(lambda: m.network.node_id in m.network.revocations()[1], timeout=15)
        serial = certificate_of(m).serial
        await asyncio.sleep(1.0)
        assert certificate_of(m).serial == serial
    finally:
        await stop_all(m, admin)


async def test_each_role_change_reaches_a_member_that_only_has_the_admin(tmp_path, local):
    admin, m = await build_pair(tmp_path, local, role="editor")
    try:
        for role, permissions in (("viewer", ("client",)), ("editor", ("client", "reports"))):
            await asyncio.to_thread(membership.grant_roles, admin, m.network.node_id, [role])
            await admin.network.revocations_changed()
            await eventually(lambda: renews_on(admin, m, permissions), timeout=30)
    finally:
        await stop_all(m, admin)


async def test_a_member_that_the_admin_refuses_recovers_after_a_restart(
    tmp_path, local, monkeypatch
):
    admin, m = await build_pair(tmp_path, local)
    renew_if_due = membership.renew_if_due

    async def only_the_admin(runtime):
        return await renew_if_due(runtime) if runtime is admin.network else False

    try:
        with monkeypatch.context() as patch:
            patch.setattr(membership, "renew_if_due", only_the_admin)
            membership.grant_roles(admin, m.network.node_id, ["editor"])
            await admin.network.peers.close_revoked()
            await stop_node(m)
        assert certificate_of(m).permissions == ("client",)
        assert m.network.node_id not in m.network.revocations()[1]
        m = node_app(tmp_path, local, "m", ("client",))
        await start_node(m)
        await eventually(lambda: renews_on(admin, m, ("client", "reports")), timeout=30)
    finally:
        await stop_all(m, admin)


@pytest.mark.parametrize(
    ("before", "during", "permissions"),
    [("viewer", "editor", ("client", "reports")), ("editor", "viewer", ("client",))],
    ids=["added", "removed"],
)
async def test_a_change_just_after_the_renewal_reads_the_grant_reaches_the_member(
    tmp_path, local, monkeypatch, before, during, permissions
):
    admin, m = await build_pair(tmp_path, local, role=before)
    read_grant = membership._read_grant
    changes = []

    def read_then_change(runtime, node_id):
        grant = read_grant(runtime, node_id)
        if not changes:
            changes.append(membership.grant_roles(admin, node_id, [during]))
        return grant

    monkeypatch.setattr(membership, "_read_grant", read_then_change)
    try:
        m.network.request_renewal()
        await eventually(lambda: bool(changes), timeout=15)
        await admin.network.revocations_changed()
        await eventually(lambda: renews_on(admin, m, permissions), timeout=30)
    finally:
        await stop_all(m, admin)


async def renewed_by_admin(admin, m) -> Certificate:
    """The certificate that the admin gives to ``m`` now; ``m`` does not store it."""

    session = SimpleNamespace(certificate=certificate_of(m))
    answer = await membership._on_renew(admin.network, session, {})
    return Certificate.from_json(answer["certificate"])


async def test_a_renewal_waits_for_a_role_change_that_is_not_committed(
    tmp_path, local, no_renewal, monkeypatch
):
    admin, m = await build_pair(tmp_path, local, role="editor")
    write_row = membership.write_framework_row
    written, commit = threading.Event(), threading.Event()

    def write_and_hold(session, table, row):
        write_row(session, table, row)
        written.set()
        assert commit.wait(15)

    monkeypatch.setattr(membership, "write_framework_row", write_and_hold)
    try:
        change = asyncio.create_task(
            asyncio.to_thread(membership.grant_roles, admin, m.network.node_id, ["viewer"])
        )
        assert await asyncio.to_thread(written.wait, 15)
        renewal = asyncio.create_task(renewed_by_admin(admin, m))
        # The cut-off has its time already, and no other connection can read it yet.
        await asyncio.sleep(0.3)
        commit.set()
        await change
        renewed = await renewal
        assert renewed.permissions == ("client",)
        assert not admin.network.is_superseded(renewed)
    finally:
        commit.set()
        await stop_all(m, admin)


async def test_a_role_change_and_a_renewal_in_the_same_millisecond_keep_their_order(
    tmp_path, local, no_renewal, monkeypatch
):
    admin, m = await build_pair(tmp_path, local, role="editor")
    try:
        start = math.floor(time.time()) + 0.0002
        monkeypatch.setattr(admin.network, "now", lambda: start)
        before = await renewed_by_admin(admin, m)
        monkeypatch.setattr(admin.network, "now", lambda: start + 0.0002)
        await asyncio.to_thread(membership.grant_roles, admin, m.network.node_id, ["viewer"])
        monkeypatch.setattr(admin.network, "now", lambda: start + 0.0004)
        after = await renewed_by_admin(admin, m)
        assert admin.network.is_superseded(before)
        assert not admin.network.is_superseded(after)
        assert after.permissions == ("client",)
    finally:
        await stop_all(m, admin)


LIFETIMES = {"viewer": 3600.0, "editor": 7200.0}


async def lifetime_cluster(tmp_path, local, lifetimes=LIFETIMES, role="viewer"):
    """An admin with role lifetimes, and a started member that joined with ``role``."""

    admin = node_app(
        tmp_path,
        local,
        "admin",
        ("admin",),
        renew_before_seconds=100.0,
        role_certificate_ttl_seconds=lifetimes,
    )
    membership.init_network(admin)
    await start_node(admin)
    roles = (role,) if isinstance(role, str) else tuple(role)
    m = node_app(tmp_path, local, "m", ("client",), renew_before_seconds=100.0)
    await membership.join(m, membership.create_invite(admin, roles=roles, tenant=None))
    await start_node(m)
    return admin, m


def lifetime_of(certificate: Certificate) -> float:
    return certificate.expires_at - certificate.issued_at


async def test_join_uses_the_role_certificate_lifetime(tmp_path, local):
    admin, m = await lifetime_cluster(tmp_path, local)
    try:
        assert lifetime_of(certificate_of(m)) == pytest.approx(3600.0)
        assert lifetime_of(certificate_of(admin)) == pytest.approx(
            admin.network.config.certificate_ttl_seconds
        )
    finally:
        await stop_all(m, admin)


async def test_renewal_uses_the_role_certificate_lifetime(tmp_path, local, no_renewal):
    admin, m = await lifetime_cluster(tmp_path, local)
    try:
        await asyncio.to_thread(membership.grant_roles, admin, m.network.node_id, ["editor"])
        await admin.network.revocations_changed()
        m.network.request_renewal()
        assert await no_renewal(m.network)
        assert lifetime_of(certificate_of(m)) == pytest.approx(7200.0)
    finally:
        await stop_all(m, admin)


async def test_shortest_role_lifetime_wins(tmp_path, local):
    admin, m = await lifetime_cluster(tmp_path, local, role=("viewer", "editor"))
    try:
        assert lifetime_of(certificate_of(m)) == pytest.approx(3600.0)
    finally:
        await stop_all(m, admin)


async def test_a_role_without_a_lifetime_keeps_the_default(tmp_path, local):
    admin, m = await lifetime_cluster(tmp_path, local, lifetimes={"editor": 7200.0})
    try:
        assert lifetime_of(certificate_of(m)) == pytest.approx(
            admin.network.config.certificate_ttl_seconds
        )
    finally:
        await stop_all(m, admin)


async def test_unknown_role_lifetime_is_refused_at_start(tmp_path, local):
    admin = node_app(
        tmp_path,
        local,
        "admin",
        ("admin",),
        renew_before_seconds=100.0,
        role_certificate_ttl_seconds={"nobody": 3600.0},
    )
    membership.init_network(admin)
    try:
        with pytest.raises(NetworkConfigError, match="not a role of the access model"):
            await start_node(admin)
    finally:
        await stop_node(admin)


# ---- a stored grant and an access model that changed ----------------------------------------

FULL = Access(
    permissions=("client", "reports", "export"),
    roles={"viewer": ("client",), "exporter": ("client", "export")},
)
WITHOUT_REPORTS = Access(
    permissions=("client", "export"),
    roles={"viewer": ("client",), "exporter": ("client", "export")},
)


def model_app(tmp_path: Path, local: LocalNetwork, name: str, roles, access: Access, **options):
    app = make_app(
        tmp_path,
        name,
        app_name="model-app",
        network=make_network(
            local,
            roles=roles,
            data_permissions=("admin", "client"),
            claim_permissions=(),
            **options,
        ),
        access=access,
    )
    initialize_managed_schema_if_needed(app)
    return app


def stored_roles(admin, node_id: str) -> list[str]:
    with admin.network.session() as session:
        return json.loads(
            session.execute(
                NETWORK_GRANTS_TABLE.select().where(NETWORK_GRANTS_TABLE.c.node_id == node_id)
            )
            .mappings()
            .one()["roles"]
        )


def member_row(admin, node_id: str) -> dict:
    return {row["node_id"]: row for row in _members(admin.network)}[node_id]


async def joined_member(tmp_path, local, roles, access=FULL, **options):
    """A started admin and a started member that joined with ``roles``."""

    admin = model_app(tmp_path, local, "admin", ("admin",), access, **options)
    membership.init_network(admin)
    await start_node(admin)
    m = model_app(tmp_path, local, "m", ("client",), access)
    await membership.join(m, membership.create_invite(admin, roles=roles, tenant=None))
    await start_node(m)
    return admin, m


async def restart_admin(admin, tmp_path, local, access, **options):
    await stop_node(admin)
    admin = model_app(tmp_path, local, "admin", ("admin",), access, **options)
    await start_node(admin)
    return admin


async def renew(renewal, admin, m) -> bool:
    await eventually(lambda: session_to(m, admin.network.node_id) is not None, timeout=15)
    m.network.request_renewal()
    return await renewal(m.network)


async def test_a_dropped_permission_leaves_the_certificate_and_comes_back(
    tmp_path, local, no_renewal, caplog
):
    admin, m = await joined_member(tmp_path, local, ("client", "reports"))
    node_id = m.network.node_id
    try:
        assert certificate_of(m).permissions == ("client", "reports")
        admin = await restart_admin(admin, tmp_path, local, WITHOUT_REPORTS)
        with caplog.at_level(logging.WARNING, logger="stackemic.network"):
            assert await renew(no_renewal, admin, m)
            assert certificate_of(m).permissions == ("client",)
            assert await renew(no_renewal, admin, m)
        ignored = [r for r in caplog.records if "does not declare" in r.getMessage()]
        assert len(ignored) == 1
        assert node_id in ignored[0].getMessage() and "reports" in ignored[0].getMessage()
        assert stored_roles(admin, node_id) == ["client", "reports"]

        await eventually(
            lambda: member_row(admin, node_id)["permissions"] == ["client"], timeout=15
        )
        row = member_row(admin, node_id)
        assert (row["granted"], row["undeclared"]) == (["client", "reports"], ["reports"])
        assert (row["withheld"], row["pending"]) == ({}, False)

        admin = await restart_admin(admin, tmp_path, local, FULL)
        assert await renew(no_renewal, admin, m)
        assert certificate_of(m).permissions == ("client", "reports")
    finally:
        await stop_all(m, admin)


async def test_a_dropped_role_is_ignored_by_the_renewal(tmp_path, local, no_renewal):
    admin, m = await joined_member(tmp_path, local, ("viewer", "exporter"))
    try:
        assert certificate_of(m).permissions == ("client", "export")
        only_viewer = Access(permissions=("client", "export"), roles={"viewer": ("client",)})
        admin = await restart_admin(admin, tmp_path, local, only_viewer)
        assert await renew(no_renewal, admin, m)
        assert certificate_of(m).permissions == ("client",)
        assert stored_roles(admin, m.network.node_id) == ["exporter", "viewer"]
    finally:
        await stop_all(m, admin)


async def test_a_permission_with_an_unmet_requirement_is_not_in_the_new_certificate(
    tmp_path, local, no_renewal
):
    admin, m = await joined_member(tmp_path, local, ("client", "reports"))
    try:
        stricter = Access(
            permissions=("client", "reports", "export"), requires={"reports": ("export",)}
        )
        admin = await restart_admin(admin, tmp_path, local, stricter)
        assert await renew(no_renewal, admin, m)
        assert certificate_of(m).permissions == ("client",)
        row = member_row(admin, m.network.node_id)
        assert (row["undeclared"], row["withheld"]) == ([], {"reports": ["export"]})
    finally:
        await stop_all(m, admin)


async def test_a_grant_with_no_declared_name_is_refused_and_the_member_logs_it_once(
    tmp_path, local, no_renewal, caplog
):
    admin, m = await joined_member(tmp_path, local, ("reports",))
    before = certificate_of(m)
    try:
        admin = await restart_admin(admin, tmp_path, local, WITHOUT_REPORTS)
        with caplog.at_level(logging.WARNING, logger="stackemic.network"):
            assert not await renew(no_renewal, admin, m)
            assert not await renew(no_renewal, admin, m)
        failures = [r for r in caplog.records if "certificate renewal failed" in r.getMessage()]
        assert len(failures) == 1
        assert "'reports'" in failures[0].getMessage()
        assert certificate_of(m) == before
        assert stored_roles(admin, m.network.node_id) == ["reports"]
    finally:
        await stop_all(m, admin)


async def test_an_ignored_role_does_not_set_the_certificate_lifetime(tmp_path, local, no_renewal):
    admin, m = await joined_member(
        tmp_path,
        local,
        ("viewer", "exporter"),
        renew_before_seconds=100.0,
        role_certificate_ttl_seconds={"exporter": 3600.0},
    )
    try:
        assert lifetime_of(certificate_of(m)) == pytest.approx(3600.0)
        only_viewer = Access(permissions=("client", "export"), roles={"viewer": ("client",)})
        admin = await restart_admin(admin, tmp_path, local, only_viewer)
        assert await renew(no_renewal, admin, m)
        assert lifetime_of(certificate_of(m)) == pytest.approx(
            admin.network.config.certificate_ttl_seconds
        )
    finally:
        await stop_all(m, admin)


async def test_typed_names_stay_strict_after_a_permission_is_dropped(tmp_path, local, no_renewal):
    admin, m = await joined_member(tmp_path, local, ("client", "reports"))
    node_id = m.network.node_id
    try:
        admin = await restart_admin(admin, tmp_path, local, WITHOUT_REPORTS)
        with pytest.raises(MembershipError, match="'reports', which this application"):
            membership.create_invite(admin, roles=("client", "reports"), tenant=None)
        with pytest.raises(MembershipError, match="'reports', which this application"):
            membership.grant_roles(admin, node_id, ["client", "reports"])
        assert stored_roles(admin, node_id) == ["client", "reports"]
        assert admin.network.revocations()[1] == {}
    finally:
        await stop_all(m, admin)
