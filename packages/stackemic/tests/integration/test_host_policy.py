from __future__ import annotations

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.tooling.testing import testing_database_for
from stackemic.websocket import WEBSOCKET, WebSocketConnection
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ._helpers import make_public_app


class HostSurface(Stack(BaseModel)):
    __tablename__ = "host_policy_surfaces"

    name: str

    @GET("ping")
    def ping(self) -> str:
        return "pong"



class SocketSurface(Stack(BaseModel)):
    __tablename__ = "host_policy_sockets"

    name: str

    @WEBSOCKET("/ws/echo")
    async def echo(self, websocket: WebSocketConnection):
        await websocket.accept()
        await websocket.send_text("open")
        await websocket.close()


PING = "/host_policy_surfaces/ping"
SOCKET = "/host_policy_sockets/ws/echo"


@pytest.fixture(params=["starlette", "fastapi"])
def adapter(request) -> str:
    return request.param


def _client(app, base_url: str = "http://127.0.0.1:8000") -> TestClient:
    return TestClient(app.app, base_url=base_url)


def _status(client: TestClient, path: str, host: str | None = None) -> int:
    return client.get(path, headers={} if host is None else {"host": host}).status_code


@pytest.mark.parametrize("path", [PING, "/_stackemic/health"])
def test_a_loopback_server_refuses_a_foreign_host(adapter: str, path: str) -> None:
    app = make_public_app("host_loopback", stacks=[HostSurface], adapters=[adapter])
    with _client(app) as client:
        assert _status(client, path, "evil.example") == 421
        assert _status(client, path, "evil.example:8000") == 421
        for host in ("localhost", "127.0.0.1:8000", "[::1]:8000"):
            assert _status(client, path, host) != 421


def test_a_server_name_without_settings_passes(adapter: str) -> None:
    app = make_public_app("host_testserver", stacks=[HostSurface], adapters=[adapter])
    with TestClient(app.app) as client:
        assert _status(client, PING) == 200
        assert _status(client, PING, "anything.example") == 200


def test_a_public_origin_is_the_accepted_host(adapter: str) -> None:
    app = make_public_app(
        "host_public",
        stacks=[HostSurface],
        adapters=[adapter],
        public_origin="https://shop.example.com",
    )
    with TestClient(app.app) as client:
        assert _status(client, PING, "shop.example.com") == 200
        assert _status(client, PING, "SHOP.example.com:443") == 200
        assert _status(client, PING, "other.example.com") == 421
        assert _status(client, PING) == 421


@pytest.mark.parametrize(
    ("allowed", "host", "status"),
    [
        (["api.example.com"], "api.example.com", 200),
        (["*.example.com"], "eu.example.com:9000", 200),
        (["*.example.com"], "example.org", 421),
        (["*"], "evil.example", 200),
    ],
)
def test_allowed_hosts_patterns(adapter: str, allowed, host: str, status: int) -> None:
    app = make_public_app(
        "host_patterns", stacks=[HostSurface], adapters=[adapter], allowed_hosts=allowed
    )
    with _client(app) as client:
        assert _status(client, PING, host) == status


def test_a_websocket_with_a_foreign_host_is_refused() -> None:
    app = make_public_app("host_socket", stacks=[SocketSurface], adapters=["starlette"])
    with _client(app) as client:
        with client.websocket_connect(f"ws://127.0.0.1:8000{SOCKET}") as socket:
            assert socket.receive_text() == "open"
        with pytest.raises(WebSocketDisconnect) as refused:
            url = f"ws://127.0.0.1:8000{SOCKET}"
            with client.websocket_connect(url, headers={"host": "evil.example"}) as socket:
                socket.receive_text()
    assert refused.value.code == 1008


def test_a_preserved_child_does_not_repeat_the_check(adapter: str) -> None:
    child = make_public_app("host_child", stacks=[HostSurface], adapters=[adapter])
    root = Stackemic(
        "host_root",
        apps=[child],
        apps_modes={"host_child": "preserve"},
        adapters=[adapter],
        database=testing_database_for([]),
        public_origin="https://shop.example.com",
    )
    with _client(root) as client:
        assert _status(client, f"/apps/host_child{PING}", "shop.example.com") == 200
        assert _status(client, f"/apps/host_child{PING}", "other.example.com") == 421
