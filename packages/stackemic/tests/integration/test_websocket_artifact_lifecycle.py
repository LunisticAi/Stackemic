"""Native WebSocket routes must survive artifact generation and application startup."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.devtools.devtools_view_cache import validate_devtools_view_v5
from stackemic.websocket import WEBSOCKET, WebSocketConnection
from starlette.testclient import TestClient


class HttpProbe(Stack(BaseModel)):
    @GET("ping")
    def ping(self) -> str:
        return "pong"


class SocketProbe(Stack(BaseModel)):
    @WEBSOCKET("live/{room}")
    async def live(self, websocket: WebSocketConnection, room: str) -> None:
        """Send the room name through a native socket."""
        await websocket.accept()
        await websocket.send_json({"room": room})
        await websocket.close()


class MixedProbe(Stack(BaseModel)):
    @GET("ping")
    def ping(self) -> str:
        return "pong"

    @WEBSOCKET("live/{room}")
    async def live(self, websocket: WebSocketConnection, room: str) -> None:
        """Send the room name through a native socket."""
        await websocket.accept()
        await websocket.send_json({"room": room})
        await websocket.close()


def make_application(folder: Path, stack: type, **options) -> Stackemic:
    app = Stackemic(
        f"topology-{stack.__name__.lower()}",
        project_root=folder,
        stacks=[stack],
        database=SQLite(str(folder / "probe.db")),
        schema_management={"mode": "bootstrap"},
        adapters=[StarletteAdapter()],
        policy_defaults={"auth": {"enabled": False, "required": False}},
        mode="dev",
        **options,
    )
    return app


def assert_socket_artifacts(api: Stackemic) -> dict:
    cache = get_project_cache_dir_by_key(api.project_key)
    view = json.loads((cache / "devtools_view.json").read_text())
    strict = json.loads((cache / "stackemic.artifacts.json").read_text())
    validate_devtools_view_v5(view)
    for route in api.config.iter_routes():
        if route.http_method != "WEBSOCKET":
            continue
        endpoint_id = view["route_endpoint_ids"][route.id]
        endpoint = view["endpoints"][endpoint_id]
        assert strict["endpoints"][endpoint_id]["response_transport"] == "websocket"
        assert endpoint["method"] == "WEBSOCKET"
        assert endpoint["path"] == route.path
        assert endpoint["method_name"] == route.method_name
        assert endpoint_id in view["stacks"][endpoint["stack_id"]]["endpoint_ids"]
        assert endpoint_id in view["models"][endpoint["model_id"]]["endpoint_ids"]
        output_name = api.primary_adapter_name
        exposures = endpoint["adapter_exposure"][output_name]
        assert any(item["transport"] == "websocket" and item["visible"] for item in exposures)
        entity_ids = endpoint["adapter_entity_ids"][output_name]
        assert entity_ids
        entities = {item["id"]: item for item in view["adapter_documents"][output_name]["entities"]}
        assert all(entities[entity_id]["route_id"] == route.id for entity_id in entity_ids)
        assert all(entities[entity_id]["kind"] == "websocket.channel" for entity_id in entity_ids)
        assert "virtual:stackemic" in endpoint["snippets"]["javascript"]
        assert ".dispose()" in endpoint["snippets"]["javascript"]
        assert "await " not in endpoint["snippets"]["javascript"]

    return view


@pytest.mark.parametrize("stack", [HttpProbe, MixedProbe, SocketProbe])
def test_native_sync_retains_websocket_topology(tmp_path, stack):
    api = make_application(tmp_path, stack)
    api.sync()
    assert_socket_artifacts(api)


@pytest.mark.parametrize("stack", [HttpProbe, MixedProbe, SocketProbe])
def test_native_dev_lifespan_retains_websocket_topology(tmp_path, stack):
    api = make_application(tmp_path, stack)
    with TestClient(api.app) as client:
        assert_socket_artifacts(api)
        for route in api.config.iter_routes():
            if route.http_method == "WEBSOCKET":
                with client.websocket_connect(route.path.replace("{room}", "test")) as socket:
                    assert socket.receive_json() == {"room": "test"}


def test_merged_websocket_application_retains_artifacts_and_lifespan(tmp_path):
    child = make_application(tmp_path / "child", SocketProbe)
    api = make_application(
        tmp_path / "root",
        HttpProbe,
        apps=[child],
        apps_modes={child.name: "merge"},
    )
    api.sync()
    view = assert_socket_artifacts(api)
    assert view["applications"][child.name]["mode"] == "merge"
    for endpoint in view["endpoints"].values():
        if endpoint["method"] == "WEBSOCKET":
            assert view["stacks"][endpoint["stack_id"]]["application_id"] == child.name
    with TestClient(api.app) as client:
        assert_socket_artifacts(api)
        route = next(
            route for route in api.config.iter_routes() if route.http_method == "WEBSOCKET"
        )
        with client.websocket_connect(route.path.replace("{room}", "merged")) as socket:
            assert socket.receive_json() == {"room": "merged"}
