from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from stackemic import GET, POST, STREAM, BaseModel, DownloadFile, Stack
from stackemic.access import Access
from stackemic.core.errors import NotFoundError
from stackemic.core.identity.tenancy import current_tenant
from stackemic.mesh import LocalNetwork, NetworkConfigError, PeerCallError
from stackemic.runtime.network import rpc
from stackemic.runtime.network import runtime as rpc_runtime
from stackemic.runtime.network.rpc import PeerPrincipal

from ._network_helpers import (
    eventually,
    introduce,
    make_app,
    make_network,
    new_network_seed,
    provision,
    start_node,
    state_of,
    stop_node,
)


class Runner(Stack(BaseModel)):
    __tablename__ = "peer_call_runner"

    @GET("status", permissions=["client"])
    async def status(self, job_id: str = "none"):
        return {"job": job_id}

    @GET("whoami", permissions=["client"])
    async def whoami(self):
        user = self.current_user
        return {
            "is_principal": isinstance(user, PeerPrincipal),
            "node": user.node_id,
            "granted": list(user.granted),
            "tenant": current_tenant(),
        }

    @GET("missing", permissions=["client"])
    async def missing(self):
        raise NotFoundError("job not found")

    @GET("secret", permissions=["admin"])
    async def secret(self):
        return {"secret": True}

    @GET("hidden")
    async def hidden(self):
        return {"hidden": True}


async def _not_an_endpoint():  # pragma: no cover - never called
    return None


def build_pair(tmp_path: Path, *, tenant: str | None = None, expose=None):
    local = LocalNetwork()
    seed = new_network_seed()
    expose = expose or (Runner.status, Runner.whoami, Runner.missing, Runner.secret)
    server = make_app(
        tmp_path,
        "server",
        network=make_network(local, roles=("runner",), expose=expose),
        stacks=[Runner],
    )
    client = make_app(
        tmp_path, "client", network=make_network(local, roles=("client",)), stacks=[Runner]
    )
    provision(server, seed)
    provision(client, seed, tenant=tenant)
    introduce(client, server)
    return server, client


async def connected(server, client):
    await start_node(server)
    await start_node(client)
    await eventually(lambda: state_of(client, server.network.node_id) == "connected")


async def test_exposed_route_returns_data(tmp_path):
    server, client = build_pair(tmp_path)
    try:
        await connected(server, client)
        data = await client.network.api.call(
            server.network.node_id, Runner.status, {"job_id": "j1"}
        )
        assert data == {"job": "j1"}
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_unexposed_and_missing_permission_routes_are_refused(tmp_path):
    server, client = build_pair(tmp_path)
    try:
        await connected(server, client)
        for route, code in (
            (Runner.hidden, "peer_unauthorized"),
            (Runner.secret, "permission_denied"),
        ):
            with pytest.raises(PeerCallError) as raised:
                await client.network.api.call(server.network.node_id, route, {})
            assert (raised.value.code, raised.value.status) == (code, 403)
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_a_refusal_names_the_version_difference_between_the_nodes(tmp_path):
    server, client = build_pair(tmp_path)
    server.network.versions = replace(server.network.versions, application="2.0.0")
    try:
        await connected(server, client)
        with pytest.raises(PeerCallError) as raised:
            await client.network.api.call(server.network.node_id, Runner.hidden, {})
        assert raised.value.code == "peer_unauthorized" and raised.value.status == 403
        assert "2.0.0" in raised.value.message
        assert client.network.versions.stackemic in raised.value.message
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_a_refusal_between_nodes_of_equal_versions_has_no_version_text(tmp_path):
    server, client = build_pair(tmp_path)
    try:
        await connected(server, client)
        with pytest.raises(PeerCallError) as raised:
            await client.network.api.call(server.network.node_id, Runner.hidden, {})
        assert raised.value.code == "peer_unauthorized"
        assert " runs stackemic " not in raised.value.message
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_current_user_is_the_peer_principal(tmp_path):
    server, client = build_pair(tmp_path)
    try:
        await connected(server, client)
        data = await client.network.api.call(server.network.node_id, Runner.whoami, {})
        assert data == {
            "is_principal": True,
            "node": client.network.node_id,
            "granted": ["client"],
            "tenant": None,
        }
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_tenant_certificate_binds_the_tenant(tmp_path):
    server, client = build_pair(tmp_path, tenant="acme")
    try:
        await connected(server, client)
        data = await client.network.api.call(server.network.node_id, Runner.whoami, {})
        assert data["tenant"] == "acme"
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_endpoint_error_status_and_code_propagate(tmp_path):
    server, client = build_pair(tmp_path)
    try:
        await connected(server, client)
        with pytest.raises(PeerCallError) as raised:
            await client.network.api.call(server.network.node_id, Runner.missing, {})
        assert (raised.value.code, raised.value.status) == ("not_found", 404)
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_a_call_to_a_streaming_route_raises_before_any_traffic(tmp_path, monkeypatch):
    async def events(self) -> AsyncIterator[dict[str, int]]:
        yield {"n": 1}

    Streamer = type(
        "Streamer",
        (Stack(BaseModel),),
        {
            "__tablename__": "peer_call_streamer",
            "events": STREAM(POST("events", permissions=["client"])(events)),
        },
    )
    local = LocalNetwork()
    seed = new_network_seed()
    server = make_app(
        tmp_path,
        "streamer",
        network=make_network(local, roles=("runner",), expose=(Streamer.events,)),
        stacks=[Streamer],
    )
    client = make_app(
        tmp_path, "client", network=make_network(local, roles=("client",)), stacks=[Streamer]
    )
    provision(server, seed)
    provision(client, seed)
    introduce(client, server)
    try:
        await connected(server, client)
        sent = []
        original = rpc.request

        async def spy(*args, **kwargs):
            sent.append(args)
            return await original(*args, **kwargs)

        monkeypatch.setattr(rpc_runtime, "request", spy)
        with pytest.raises(ValueError, match="stream route"):
            await client.network.api.call(server.network.node_id, Streamer.events, {})
        assert sent == []
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_a_call_to_the_own_node_is_a_value_error(tmp_path):
    server, client = build_pair(tmp_path)
    try:
        await connected(server, client)
        with pytest.raises(ValueError, match="this node"):
            await client.network.api.call(client.network.node_id, Runner.status, {})
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_unknown_expose_key_fails_at_start(tmp_path):
    local = LocalNetwork()
    app = make_app(
        tmp_path,
        "ghost",
        network=make_network(local, roles=("runner",), expose=(_not_an_endpoint,)),
        stacks=[Runner],
    )
    provision(app, new_network_seed())
    try:
        with pytest.raises(NetworkConfigError, match="is not a mounted endpoint"):
            await start_node(app)
    finally:
        await stop_node(app)


class PeerRenders(Stack(BaseModel)):
    __tablename__ = "peer_call_renders"

    @GET("artifact", permissions=["client"])
    async def artifact(self) -> DownloadFile:
        return DownloadFile.from_bytes(b"mp4", filename="deck.mp4")


async def test_exposed_file_route_fails_at_start(tmp_path):
    local = LocalNetwork()
    app = make_app(
        tmp_path,
        "renders",
        network=make_network(
            local,
            roles=("runner",),
            expose=(PeerRenders.artifact,),
        ),
        stacks=[PeerRenders],
    )
    provision(app, new_network_seed())
    try:
        with pytest.raises(NetworkConfigError, match="returns DownloadFile"):
            await start_node(app)
    finally:
        await stop_node(app)


async def test_the_exposed_map_is_keyed_by_route_id(tmp_path):
    server, client = build_pair(tmp_path)
    route = server._managed_execution.route_for_callable(Runner.status)
    try:
        await connected(server, client)
        assert route.id in server.network.exposed
        assert "Runner.status" not in server.network.exposed
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_a_call_with_an_unmounted_function_is_a_value_error(tmp_path):
    server, client = build_pair(tmp_path)
    try:
        await connected(server, client)
        with pytest.raises(ValueError, match="not a mounted endpoint"):
            await client.network.api.call(server.network.node_id, _not_an_endpoint, {})
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_an_unknown_route_id_is_unauthorized(tmp_path):
    server, client = build_pair(tmp_path)
    try:
        await connected(server, client)
        session = await client.network.peers.connect(server.network.node_id)
        with pytest.raises(PeerCallError) as raised:
            await rpc.request(
                session.connection,
                "network.call",
                {"route": "Runner.status", "payload": {}},
                max_bytes=1 << 20,
                timeout=5,
            )
        assert (raised.value.code, raised.value.status) == ("peer_unauthorized", 403)
    finally:
        await stop_node(client)
        await stop_node(server)


class Guarded(Stack(BaseModel)):
    __tablename__ = "peer_call_guarded"

    @GET("client_role", permissions=["client"])
    async def client_role(self):
        user = self.current_user
        return {"is_principal": isinstance(user, PeerPrincipal), "granted": list(user.granted)}

    @GET("admin_role", permissions=["admin"])
    async def admin_role(self):  # pragma: no cover - a client must be refused before this runs
        return {"reached": True}

    @GET("records", permissions=["records:read"])
    async def records(self):  # pragma: no cover - a client must be refused before this runs
        return {"reached": True}


def build_guarded(tmp_path: Path):
    local = LocalNetwork()
    seed = new_network_seed()
    expose = (Guarded.client_role, Guarded.admin_role, Guarded.records)
    server = make_app(
        tmp_path,
        "server",
        network=make_network(local, roles=("runner",), expose=expose),
        stacks=[Guarded],
        access=Access(permissions=("client", "runner", "records:read")),
    )
    client = make_app(
        tmp_path,
        "client",
        network=make_network(local, roles=("client",)),
        stacks=[Guarded],
        access=Access(permissions=("client", "runner", "records:read")),
    )
    provision(server, seed)
    provision(client, seed)
    introduce(client, server)
    return server, client


async def test_a_route_permission_is_granted_by_the_certificate_or_refused(tmp_path):
    server, client = build_guarded(tmp_path)
    try:
        await connected(server, client)
        data = await client.network.api.call(server.network.node_id, Guarded.client_role, {})
        assert data == {"is_principal": True, "granted": ["client"]}
        with pytest.raises(PeerCallError) as raised:
            await client.network.api.call(server.network.node_id, Guarded.admin_role, {})
        assert raised.value.status == 403
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_a_route_permission_missing_from_the_certificate_is_refused(tmp_path):
    server, client = build_guarded(tmp_path)
    try:
        await connected(server, client)
        with pytest.raises(PeerCallError) as raised:
            await client.network.api.call(server.network.node_id, Guarded.records, {})
        assert raised.value.status == 403
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_a_peer_call_to_an_auth_required_route_runs_with_the_peer_principal(tmp_path):
    server, client = build_guarded(tmp_path)
    try:
        await connected(server, client)
        data = await client.network.api.call(server.network.node_id, Guarded.client_role, {})
        assert data["is_principal"] is True
    finally:
        await stop_node(client)
        await stop_node(server)


class Plain(Stack(BaseModel)):
    __tablename__ = "peer_call_plain"

    @GET("open")
    async def open_route(self):
        return {"ok": True}

    @GET("who", permissions=["client"])
    async def who(self):
        return {"superuser": self.current_user.is_superuser}


async def test_a_role_grant_reaches_the_route_as_its_permissions(tmp_path):
    local = LocalNetwork()
    seed = new_network_seed()
    access = Access(permissions=("client", "runner"), roles={"caller": ("client",)})
    server = make_app(
        tmp_path,
        "server",
        network=make_network(local, roles=("runner",), expose=(Plain.who,)),
        stacks=[Plain],
        access=access,
    )
    client = make_app(
        tmp_path,
        "client",
        network=make_network(local, roles=("caller",)),
        stacks=[Plain],
        access=access,
    )
    provision(server, seed)
    provision(client, seed, permissions=access.expand(("caller",)))
    introduce(client, server)
    try:
        await connected(server, client)
        data = await client.network.api.call(server.network.node_id, Plain.who, {})
        assert data == {"superuser": False}
    finally:
        await stop_node(client)
        await stop_node(server)


async def test_an_exposed_route_without_permissions_fails_at_start(tmp_path):
    local = LocalNetwork()
    app = make_app(
        tmp_path,
        "open",
        network=make_network(local, roles=("runner",), expose=(Plain.open_route,)),
        stacks=[Plain],
    )
    provision(app, new_network_seed())
    with pytest.raises(NetworkConfigError, match="has no permissions="):
        await start_node(app)
    await stop_node(app)


def test_a_peer_principal_is_never_a_superuser():
    principal = PeerPrincipal("n" * 64, ("admin",), None)
    assert principal.is_superuser is False
