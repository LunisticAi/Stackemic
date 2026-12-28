"""Named generated clients: the builder, its selection rules and the built-in output."""

from __future__ import annotations

import pytest
from stackemic import GET, BaseModel, DownloadFile, Model, Stack, Stackemic
from stackemic.adapters.sdk import ClientDefinition, ClientDefinitions, ClientsAdapter
from stackemic.tooling.testing.helpers import testing_database_for
from stackemic.websocket import WEBSOCKET


def _app(name: str = "named-clients-demo", adapters=None):
    class Task(Stack(Model)):
        __tablename__ = "named_clients_tasks"

        @GET("")
        def list(self):
            return []

        @GET("{id}")
        def get(self, id):
            return {"id": id}

    class Note(Stack(Model)):
        __tablename__ = "named_clients_notes"

        @GET("")
        def list(self):
            return []

    class Feed(Stack(BaseModel)):
        __tablename__ = "named_clients_feed"

        @WEBSOCKET("/watch")
        async def watch(self, websocket):
            await websocket.accept()
            await websocket.close()

        @GET("/export")
        def export(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"x", filename="x.bin", media_type="application/x-bin")

    from stackemic.adapters.starlette import StarletteAdapter

    return Stackemic(
        name,
        stacks=[Task, Note, Feed],
        database=testing_database_for([Task, Note, Feed]),
        adapters=adapters or [StarletteAdapter()],
        plugins=[],
    )


def _owners(api, definition: ClientDefinition) -> set[str]:
    owners = {route.id: route.owner for route in api.config.iter_routes()}
    return {owners[route_id] for route_id in definition.route_ids}


def test_clients_output_is_always_present():
    api = _app()

    assert "clients" in api.outputs
    assert api.outputs["clients"].kind == "client"
    assert isinstance(api.clients, ClientDefinitions)
    assert api.clients.definitions() == ()


def test_clients_adapter_name_is_reserved():
    from stackemic.adapters.sdk import Adapter
    from stackemic.adapters.starlette import StarletteAdapter

    class Reserved(ClientsAdapter):
        pass

    with pytest.raises(TypeError, match="reserved for generated clients"):
        Stackemic(
            "reserved",
            stacks=[],
            database=testing_database_for([]),
            adapters=[StarletteAdapter(), Reserved()],
            plugins=[],
        )
    assert issubclass(ClientsAdapter, Adapter)


def test_client_defaults_to_app_name_and_all_routes():
    api = _app("demo-app")

    client = api.clients.client()

    assert client.name == "demo-app"
    assert _owners(api, client) == {"Task", "Note", "Feed"}
    assert api.clients.definitions() == (client,)


def test_client_selects_stack_expansion():
    api = _app()

    client = api.clients.client("browser", endpoints=["Task.*", "Note.*"])

    assert _owners(api, client) == {"Task", "Note"}


def test_client_empty_selection_selects_none():
    api = _app()

    assert api.clients.client("none", endpoints=[]).route_ids == ()


def _route_id(api, owner: str, method: str) -> str:
    return next(
        str(route.id)
        for route in api.config.iter_routes()
        if route.owner == owner and route.method_name == method
    )


def test_client_endpoint_dictionary_renames_method():
    api = _app()

    client = api.clients.client(
        "browser", endpoints=["Task.*", {"Task.list": {"name": "tasks.all"}}]
    )

    assert _owners(api, client) == {"Task"}
    assert dict(client.overrides) == {_route_id(api, "Task", "list"): {"method_name": "tasks_all"}}


def test_client_accepts_a_common_dictionary_shared_with_server_surfaces():
    api = _app()
    shared = {
        "Task.list": {
            "summary": "All tasks.",
            "description": {"append": "Newest first."},
            "tags": ["tasks"],
            "access": "public",
            "arguments": {},
        }
    }

    client = api.clients.client("browser", endpoints=["Task.*"], common=shared)

    assert dict(client.overrides[_route_id(api, "Task", "list")]) == {
        "summary": "All tasks.",
        "description": {"append": "Newest first."},
        "tags": ("tasks",),
    }


@pytest.mark.parametrize("field", ["access", "arguments"])
def test_client_accepts_server_fields_in_a_shared_endpoints_object(field):
    api = _app()
    value = "public" if field == "access" else {}

    mapped = api.clients.client(
        "browser", endpoints={"Task.list": {field: value, "summary": "All."}}
    )
    listed = api.clients.client(
        "other", endpoints=["Task.*", {"Task.list": {field: value, "summary": "All."}}]
    )

    route_id = _route_id(api, "Task", "list")
    assert dict(mapped.overrides[route_id]) == {"summary": "All."}
    assert dict(listed.overrides[route_id]) == {"summary": "All."}


@pytest.mark.parametrize("field", ["access", "arguments"])
def test_client_rejects_server_fields_in_extend(field):
    api = _app()
    value = "public" if field == "access" else {}

    with pytest.raises(
        TypeError, match=f"Client 'browser' extend 'Task.list': {field!r} does not apply"
    ):
        api.clients.client("browser", endpoints=["Task.*"], extend={"Task.list": {field: value}})


def test_one_endpoints_object_serves_cli_mcp_and_client():
    from stackemic.adapters.cli import TyperAdapter
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.starlette import StarletteAdapter

    api = _app(adapters=[StarletteAdapter(), TyperAdapter(), FastMCPAdapter()])
    endpoints = [
        "Task.*",
        {"Task.list": {"name": "tasks.all", "access": "public", "arguments": {}}},
    ]

    api.typer.application(endpoints=endpoints)
    api.fastmcp.server(endpoints=endpoints)
    client = api.clients.client("browser", endpoints=endpoints)

    assert dict(client.overrides[_route_id(api, "Task", "list")]) == {"method_name": "tasks_all"}


def test_client_extend_is_the_last_writer():
    api = _app()

    client = api.clients.client(
        "browser",
        endpoints={"Task.list": {"name": "first"}},
        common={"Task.list": {"name": "second"}},
        extend={"Task.list": {"name": "third"}},
    )

    assert client.overrides[_route_id(api, "Task", "list")]["method_name"] == "third"


def test_client_disabled_endpoint_is_not_in_the_client():
    api = _app()

    client = api.clients.client(
        "browser", endpoints=["Task.*"], extend={"Task.get": {"enabled": False}}
    )

    assert client.route_ids == (_route_id(api, "Task", "list"),)
    assert dict(client.overrides) == {}


def test_client_rejects_two_endpoints_with_one_method_name():
    api = _app()

    with pytest.raises(
        ValueError, match="Client 'browser' gives method 'get' of 'Task' to two endpoints"
    ):
        api.clients.client("browser", endpoints={"Task.list": {"name": "get"}, "Task.get": {}})


def test_client_validates_common_fields_with_the_shared_rules():
    api = _app()

    with pytest.raises(ValueError, match="lowercase dot-separated logical name"):
        api.clients.client("browser", endpoints={"Task.list": {"name": "Bad Name"}})
    with pytest.raises(TypeError, match="unknown option 'command'"):
        api.clients.client("other", endpoints={"Task.list": {"command": "x"}})


def test_client_rejects_duplicate_name():
    api = _app()
    api.clients.client("browser")

    with pytest.raises(ValueError, match="Client 'browser' is already defined."):
        api.clients.client("browser")


@pytest.mark.parametrize("name", ["", "has space", "slash/name"])
def test_client_rejects_unsafe_name(name):
    api = _app()

    with pytest.raises(ValueError, match="Client name"):
        api.clients.client(name)


def test_client_keeps_websocket_and_file_routes():
    api = _app()

    client = api.clients.client("everything", endpoints=["Feed.*"])

    assert len(client.route_ids) == 2
    assert any(":WEBSOCKET:" in route_id for route_id in client.route_ids)


def test_client_definition_after_serving_fails():
    api = _app()
    api.runtime_state.lifespan_active = True

    with pytest.raises(RuntimeError, match="Clients must be defined before serving starts."):
        api.clients.client("late")
