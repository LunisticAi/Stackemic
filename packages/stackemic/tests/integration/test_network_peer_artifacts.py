from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("cryptography")

from stackemic import GET, POST, STREAM, BaseModel, Stack
from stackemic.mesh import LocalNetwork
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.websocket import WEBSOCKET, WebSocketConnection

from ._network_helpers import make_app, make_network, new_network_seed, provision


class Echo(Stack(BaseModel)):
    __tablename__ = "peer_artifacts_echo"

    @POST("call", permissions=["client"])
    async def call(self, value: str = ""):
        return {"value": value}

    @STREAM
    @GET("ticks", permissions=["client"])
    async def ticks(self):
        yield 'data: {"n": 0}\n\n'

    @WEBSOCKET("/ws/echo", auth={"permissions": ["client"]})
    async def socket(self, websocket: WebSocketConnection):
        await websocket.accept()
        await websocket.close()

    @GET("local", permissions=["client"])
    async def local(self):
        return {"ok": True}


def _artifacts(tmp_path: Path, *, expose) -> tuple[dict, object]:
    local = LocalNetwork()
    app = make_app(
        tmp_path,
        "a",
        network=make_network(local, roles=("client",), expose=expose),
        stacks=[Echo],
    )
    provision(app, new_network_seed())
    app.sync()
    path = get_project_cache_dir_by_key(app.project_key) / "stackemic.artifacts.json"
    return json.loads(path.read_text(encoding="utf-8")), app


def test_peer_routes_name_each_exposed_route(tmp_path):
    artifacts, app = _artifacts(tmp_path, expose=(Echo.call, Echo.ticks, Echo.socket))
    network = app.network
    routes = artifacts["peer_routes"]
    assert set(routes) == {
        network.route_for(Echo.call).id,
        network.route_for(Echo.ticks).id,
        network.route_for(Echo.socket).id,
    }
    kinds = {route_id: entry["kind"] for route_id, entry in routes.items()}
    assert kinds[network.route_for(Echo.call).id] == "call"
    assert kinds[network.route_for(Echo.ticks).id] == "stream"
    assert kinds[network.route_for(Echo.socket).id] == "websocket"
    for entry in routes.values():
        assert set(entry) == {"kind", "endpoint_id"}
        assert entry["endpoint_id"] in artifacts["endpoints"]
    socket = artifacts["endpoints"][routes[network.route_for(Echo.socket).id]["endpoint_id"]]
    assert socket["method"] == "WEBSOCKET"
    call = artifacts["endpoints"][routes[network.route_for(Echo.call).id]["endpoint_id"]]
    assert call["method"] == "POST"


def test_no_peer_routes_without_exposed_routes(tmp_path):
    artifacts, _ = _artifacts(tmp_path, expose=())
    assert "peer_routes" not in artifacts
