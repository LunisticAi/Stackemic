"""Public server and artifact contracts for generated browser subscriptions."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from pydantic import BaseModel as MessageModel
from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.databases.migrations import migration_connection, prepare_database
from stackemic.runtime.codegen.artifacts.client_generation.artifacts_contract import (
    assert_strict_artifact_v3,
)
from stackemic.runtime.codegen.catalog.cache import get_project_cache_dir_by_key
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.websocket import WEBSOCKET, WebSocketConnection
from starlette.testclient import TestClient


def _initialize_file_database(app: Stackemic) -> None:
    """Build the tables of a file-backed app without revisions from its models."""
    with migration_connection(app.database_runtime.engine) as connection:
        prepare_database(migration_target(app), connection, app=app)


class Change(MessageModel):
    revision: int
    workspace: str


class Snapshot(MessageModel):
    name: str
    created_at: datetime | None


SNAPSHOT_TIMES = {
    "naive": datetime(2026, 10, 20, 15, 30, 54, 430470),
    "aware": datetime(2026, 10, 20, 15, 30, 54, 430470, tzinfo=timezone.utc),
    "null": None,
}

DATETIME_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "clients"
    / "typescript"
    / "tests"
    / "fixtures"
    / "websocket-datetime-contract.json"
)


class Snapshots(Stack(BaseModel)):
    @WEBSOCKET("live", message_type=Snapshot)
    async def live_snapshots(self, websocket: WebSocketConnection):
        await websocket.accept()
        await websocket.ready()
        for name, created_at in SNAPSHOT_TIMES.items():
            await websocket.send_json(Snapshot(name=name, created_at=created_at))
        await websocket.close()


class Changes(Stack(BaseModel)):
    @WEBSOCKET("live/{workspace}", message_type=Change)
    async def live_changes(self, websocket: WebSocketConnection, workspace: str, revision: int = 1):
        await websocket.accept()
        await websocket.ready()
        await websocket.send_json(Change(revision=revision, workspace=workspace))
        await websocket.close()


def application(tmp_path):
    app = Stackemic(
        "browser-sdk",
        project_root=tmp_path,
        stacks=[Changes],
        database=SQLite(str(tmp_path / "test.db")),
        schema_management={"mode": "bootstrap"},
        adapters=[StarletteAdapter()],
        policy_defaults={"auth": {"enabled": False}},
        mode="dev",
    )
    return app


def test_generated_socket_contract(tmp_path):
    app = application(tmp_path)
    app.sync()
    artifacts = json.loads(
        (get_project_cache_dir_by_key(app.project_key) / "stackemic.artifacts.json").read_text()
    )
    assert_strict_artifact_v3(artifacts)
    stack = artifacts["stacks"][artifacts["exports"]["ChangesStack"]]
    method = stack["methods"]["live_changes"]
    endpoint = artifacts["endpoints"][method["endpoint_id"]]
    assert endpoint["method"] == "WEBSOCKET"
    assert endpoint["response_transport"] == "websocket"
    assert endpoint["path_params"] == ["workspace"]
    assert endpoint["query_params"] == ["revision"]
    assert endpoint["response_schema"]["properties"]["revision"]["type"] == "integer"
    assert method["has_body"] is False


def test_browser_protocol_ready_and_typed_message(tmp_path):
    app = application(tmp_path)
    with TestClient(app.app) as client:
        route = next(
            route for route in app.config.iter_routes() if route.http_method == "WEBSOCKET"
        )
        with client.websocket_connect(
            route.path.replace("{workspace}", "demo") + "?revision=7",
            subprotocols=["stackemic.json.v1"],
        ) as socket:
            assert socket.accepted_subprotocol == "stackemic.json.v1"
            socket.send_json({"type": "authenticate", "token": None})
            assert socket.receive_json() == {"type": "ready"}
            assert socket.receive_json() == {
                "type": "message",
                "data": {"workspace": "demo", "revision": 7},
            }


def test_datetime_messages_match_typescript_client_contract(tmp_path):
    """The TypeScript suite replays these server frames through the browser client."""
    app = Stackemic(
        "browser-datetime",
        project_root=tmp_path,
        stacks=[Snapshots],
        database=SQLite(str(tmp_path / "test.db")),
        schema_management={"mode": "bootstrap"},
        adapters=[StarletteAdapter()],
        policy_defaults={"auth": {"enabled": False}},
        mode="dev",
    )
    app.sync()
    artifacts = json.loads(
        (get_project_cache_dir_by_key(app.project_key) / "stackemic.artifacts.json").read_text()
    )
    stack = artifacts["stacks"][artifacts["exports"]["SnapshotsStack"]]
    endpoint = artifacts["endpoints"][stack["methods"]["live_snapshots"]["endpoint_id"]]
    with TestClient(app.app) as client:
        with client.websocket_connect(
            endpoint["path"], subprotocols=["stackemic.json.v1"]
        ) as socket:
            socket.send_json({"type": "authenticate", "token": None})
            assert socket.receive_json() == {"type": "ready"}
            frames = [socket.receive_json() for _ in SNAPSHOT_TIMES]

    assert frames[0]["data"]["created_at"] == "2026-10-20T15:30:54.430470"
    assert frames[1]["data"]["created_at"] == "2026-10-20T15:30:54.430470Z"
    assert frames[2]["data"]["created_at"] is None
    contract = {"response_schema": endpoint["response_schema"], "frames": frames}
    assert json.loads(DATETIME_CONTRACT.read_text()) == contract


def test_invalid_auth_frame_does_not_reach_handler(tmp_path):
    from starlette.websockets import WebSocketDisconnect

    app = application(tmp_path)
    with TestClient(app.app) as client:
        route = next(
            route for route in app.config.iter_routes() if route.http_method == "WEBSOCKET"
        )
        with client.websocket_connect(
            route.path.replace("{workspace}", "demo"), subprotocols=["stackemic.json.v1"]
        ) as socket:
            socket.send_json({"type": "message", "data": {}})
            with pytest.raises(WebSocketDisconnect) as error:
                socket.receive_json()
            assert error.value.code == 1008


def test_disconnect_before_auth_is_normal_termination(tmp_path):
    app = application(tmp_path)
    with TestClient(app.app) as client:
        route = next(
            route for route in app.config.iter_routes() if route.http_method == "WEBSOCKET"
        )
        with client.websocket_connect(
            route.path.replace("{workspace}", "demo"), subprotocols=["stackemic.json.v1"]
        ):
            pass


@pytest.mark.parametrize("token_kind", ["valid", "invalid", "missing", "missing_with_header"])
def test_browser_bearer_uses_existing_auth_policy(tmp_path, token_kind):
    from stackemic.plugins.auth import Auth, AuthConfig, current_user
    from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
    from starlette.websockets import WebSocketDisconnect

    class BrowserUser(BaseModel):
        __tablename__ = "browser_sdk_users"
        id: int
        is_active: bool
        token_version: int = 0

    class ProtectedChanges(Stack(BaseModel)):
        @WEBSOCKET("live", auth=True, message_type=dict[str, int])
        async def live(self, websocket: WebSocketConnection):
            await websocket.accept()
            await websocket.ready()
            await websocket.send_json({"user_id": current_user.get().id})
            await websocket.close()

    database = SQLite(str(tmp_path / "auth.db"))
    jwt = JWTConfig(secret_key="browser-sdk-test-secret-at-least-32-characters")
    app = Stackemic(
        "browser-auth",
        project_root=tmp_path,
        stacks=[Stack(BrowserUser), ProtectedChanges],
        database=database,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        adapters=[StarletteAdapter()],
        plugins=[Auth(AuthConfig(jwt=jwt, user_model=BrowserUser, active_field="is_active"))],
    )
    _initialize_file_database(app)
    resolved = database.build()
    with resolved.session_local() as session:
        session.add(BrowserUser(id=1, is_active=True))
        session.commit()
    token = (
        JWTProvider(jwt).create_access_token({"sub": "1"}, token_version=0)
        if token_kind == "valid"
        else ("invalid" if token_kind == "invalid" else None)
    )
    with TestClient(app.app) as client:
        route = next(
            route for route in app.config.iter_routes() if route.http_method == "WEBSOCKET"
        )
        headers = (
            {
                "Authorization": f"Bearer {JWTProvider(jwt).create_access_token({'sub': '1'}, token_version=0)}"
            }
            if token_kind == "missing_with_header"
            else {}
        )
        with client.websocket_connect(
            route.path, subprotocols=["stackemic.json.v1"], headers=headers
        ) as socket:
            socket.send_json({"type": "authenticate", "token": token})
            if token_kind == "valid":
                assert socket.receive_json() == {"type": "ready"}
                assert socket.receive_json() == {"type": "message", "data": {"user_id": 1}}
            else:
                with pytest.raises(WebSocketDisconnect) as error:
                    socket.receive_json()
                assert error.value.code == 1008


def test_preserved_application_exports_mounted_socket(tmp_path):
    child = application(tmp_path / "child")
    root = Stackemic(
        "browser-parent",
        database=SQLite(),
        project_root=tmp_path / "parent",
        apps=[child],
        apps_modes={child.name: "preserve"},
        adapters=[StarletteAdapter()],
    )
    root.sync()
    artifacts = json.loads(
        (get_project_cache_dir_by_key(root.project_key) / "stackemic.artifacts.json").read_text()
    )
    child_artifacts = artifacts["applications"][child.name]["artifacts"]
    assert_strict_artifact_v3(artifacts)
    endpoint = next(
        item for item in child_artifacts["endpoints"].values() if item["method"] == "WEBSOCKET"
    )
    assert child_artifacts["base_url"] == "/apps/browser-sdk"
    assert endpoint["path"] == "/changes/live/{workspace}"
    assert child_artifacts["exports"]["ChangesStack"] in child_artifacts["stacks"]
