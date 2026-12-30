"""The host of a merged application serves the MCP servers that the application declares."""

from __future__ import annotations

import warnings
from typing import Any

import pytest
from fastmcp import Client
from stackemic import GET, App, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.plugins.sdk import discover_plugin_providers
from stackemic.runtime.serve.startup_report import startup_facts
from stackemic.tooling.testing import testing_database_for
from starlette.testclient import TestClient

PUBLIC = {"auth": {"enabled": False, "required": False}}
HEADERS = {"accept": "application/json, text/event-stream"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


class Trees(BaseModel):
    """Trees of the child."""

    __route__ = "/trees"

    @GET("/list")
    def list_trees(self) -> dict[str, Any]:
        """List the trees."""
        return {"from": "child"}

    @GET("/secret", auth={"required": True, "enabled": True})
    def secret(self) -> dict[str, Any]:
        """Read a value that needs a caller."""
        return {"from": "hidden-value"}


class HostTrees(BaseModel):
    __route__ = "/trees"

    @GET("/list")
    def list_trees(self) -> dict[str, Any]:
        """List the trees of the host."""
        return {"from": "host"}


class TreeStack(Stack(Trees)):  # type: ignore[misc]
    """Work with the trees of the child."""


TREES = TreeStack
HOST = Stack(HostTrees)


def _app(name: str, *stacks: type, mcp: bool = True, **options: Any) -> Stackemic:
    return Stackemic(
        name,
        stacks=list(stacks),
        adapters=[StarletteAdapter(), *([FastMCPAdapter()] if mcp else [])],
        database=testing_database_for([TREES, HOST]),
        policy_defaults=PUBLIC,
        **options,
    )


def _child(*servers: str, endpoints: Any = "Trees.list_trees", **options: Any) -> Stackemic:
    child = _app("child", TREES)
    for server in servers or ("agent",):
        child.fastmcp.server(server, endpoints=endpoints, **options)
    return child


def _installed_plugins() -> list[Any]:
    """Two scopes of one merged application cannot hold the same default plugin."""
    return [
        provider.factory
        for provider in discover_plugin_providers()
        if not getattr(provider.factory, "__stackemic_provider_requires_configuration__", False)
    ]


async def _tools(server: Any) -> list[str]:
    async with Client(server) as client:
        return [tool.name for tool in await client.list_tools()]


@pytest.mark.parametrize(
    "options", [{}, {"prefix": "Shelf"}, {"path": "/shelf"}, {"path": "/shelf", "prefix": "Shelf"}]
)
async def test_the_host_serves_the_server_with_the_names_of_the_child(
    options: dict[str, Any],
) -> None:
    child = _child()
    host = _app("host", HOST, apps=[App(child, **options)], prefix="/api")

    assert host.fastmcp.names() == ("agent",)
    server = host.fastmcp.servers["agent"]
    assert (
        await _tools(server) == await _tools(child.fastmcp.servers["agent"]) == ["trees_list_trees"]
    )
    async with Client(server) as client:
        result = await client.call_tool("trees_list_trees", {})
    assert result.structured_content == {"from": "child"}


@pytest.mark.parametrize(
    "form",
    [
        None,
        "*",
        "TreeStack.*",
        ["Trees.list_trees"],
        [{"Trees.list_trees": {"name": "trees_named"}}],
        "route-id",
        "stack-id",
    ],
)
async def test_every_selection_form_keeps_its_meaning(form: Any) -> None:
    child = _app("child", TREES)
    if form == "route-id":
        form = next(r.id for r in child.config.routes if r.method_name == "list_trees")
    elif form == "stack-id":
        form = f"{next(iter(child.config.stacks))}.*"
    child.fastmcp.server("agent", endpoints=form)
    host = _app("host", HOST, apps=[App(child, path="/x", prefix="Shelf")])

    assert await _tools(host.fastmcp.servers["agent"]) == await _tools(
        child.fastmcp.servers["agent"]
    )


async def test_exact_ids_work_in_common_and_extend() -> None:
    child = _app("child", TREES)
    route_id = next(r.id for r in child.config.routes if r.method_name == "list_trees")
    child.fastmcp.server(
        "agent",
        endpoints=[route_id],
        common={route_id: {"summary": "Common text."}},
        extend={route_id: {"title": "Extended"}},
    )
    host = _app("host", HOST, apps=[App(child, prefix="Shelf")])

    async with Client(host.fastmcp.servers["agent"]) as client:
        (tool,) = await client.list_tools()
    assert "Common text." in str(tool.description)
    assert "Extended" in str(tool.model_dump())


def test_the_server_answers_over_http_and_keeps_the_rule_of_each_route() -> None:
    child = _child(endpoints="TreeStack.*")
    host = _app("host", HOST, apps=[App(child, prefix="Shelf")], prefix="/api")

    def call(client: TestClient, tool: str) -> str:
        first = client.post("/mcp/agent/", json=INITIALIZE, headers=HEADERS)
        assert first.status_code == 200, first.text
        session = {**HEADERS, "mcp-session-id": first.headers["mcp-session-id"]}
        client.post(
            "/mcp/agent/",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=session,
        )
        return client.post(
            "/mcp/agent/",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": tool, "arguments": {}},
            },
            headers=session,
        ).text

    with TestClient(host.app, base_url="http://localhost") as client:
        assert '"from":"child"' in call(client, "trees_list_trees").replace(" ", "").replace(
            "\\", ""
        )
        refused = call(client, "trees_secret")
        assert "hidden-value" not in refused and "status 403" in refused
        assert '"isError":true' in refused.replace(" ", "")


async def test_the_access_option_of_the_child_server_stays() -> None:
    child = _child(endpoints="TreeStack.*", access="public")
    host = _app("host", HOST, apps=[child])
    async with Client(host.fastmcp.servers["agent"]) as client:
        assert (await client.call_tool("trees_secret", {})).structured_content == {
            "from": "hidden-value"
        }


# ----------------------------------------------------------------------------------- mcp option


def test_the_mcp_option_renames_and_leaves_out_servers() -> None:
    def names(mcp: Any) -> tuple[str, ...]:
        child = _child("one", "two", "three")
        return tuple(_app("host", HOST, apps=[App(child, mcp=mcp)]).fastmcp.names())

    assert names(True) == ("one", "two", "three")
    assert names(False) == ()
    assert names({"one": "first", "two": False}) == ("first", "three")
    assert names({"one": "two", "two": "one"}) == ("two", "one", "three")


def test_an_unknown_server_name_stops_the_start() -> None:
    with pytest.raises(ValueError, match=r"'agnet'.*does not declare.*\[agent\]"):
        _app("host", HOST, apps=[App(_child(), mcp={"agnet": "agents"})])


def test_a_server_name_collision_names_the_application_and_the_option() -> None:
    host = _app("host", HOST, apps=[_child()])
    with pytest.raises(ValueError, match=r"'agent'.*merged application 'child'.*mcp="):
        host.fastmcp.server("agent", endpoints="HostTrees.list_trees")
    with pytest.raises(ValueError, match="'two' is already defined by the merged application"):
        _app("host", HOST, apps=[App(_child("one", "two"), mcp={"one": "two"})])


def test_a_host_without_an_mcp_adapter_is_not_silent() -> None:
    with pytest.warns(
        RuntimeWarning, match="does not serve the MCP servers of application 'child'"
    ):
        _app("host", HOST, mcp=False, apps=[_child()])
    with pytest.raises(ValueError, match="it has no MCP adapter"):
        _app("host", HOST, mcp=False, apps=[App(_child(), mcp={"agent": "agents"})])
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        _app("host", HOST, mcp=False, apps=[App(_child(), mcp=False)])


def test_a_server_declared_after_the_merge_warns() -> None:
    child = _child()
    _app("host", HOST, apps=[child])
    with pytest.warns(RuntimeWarning, match="'late' is declared after 'child' was merged into"):
        child.fastmcp.server("late", endpoints="Trees.list_trees")


# --------------------------------------------------------------------------------- native parts


async def test_native_parts_of_the_child_server_move_with_it() -> None:
    from fastmcp.server.middleware import Middleware

    seen: list[str] = []

    class Record(Middleware):
        async def on_call_tool(self, context: Any, call_next: Any) -> Any:
            seen.append(context.message.name)
            return await call_next(context)

    child = _child()
    server = child.fastmcp.servers["agent"]
    server.add_middleware(Record())

    @server.tool
    def native() -> str:
        return "native"

    host = _app("host", HOST, apps=[child])
    async with Client(host.fastmcp.servers["agent"]) as client:
        assert {tool.name for tool in await client.list_tools()} == {"trees_list_trees", "native"}
        assert (await client.call_tool("native", {})).data == "native"
    assert seen == ["native"]


# --------------------------------------------------------------------------------- launch, report


def test_the_only_server_of_the_host_stays_the_default() -> None:
    host = _app("host", HOST, apps=[_child()])
    assert host.fastmcp._launch_name(None) == "agent"
    host.fastmcp.server("own", endpoints="HostTrees.list_trees")
    assert host.fastmcp._launch_name(None) == "own"


def test_the_startup_report_names_the_application_of_a_server() -> None:
    host = _app("host", HOST, apps=[_child()])
    host.fastmcp.server("own", endpoints="HostTrees.list_trees")
    with TestClient(host.app):
        facts = startup_facts(host)
    assert facts is not None
    assert {item["server"]: item["application"] for item in facts["mcp"]} == {
        "agent": "child",
        "own": None,
    }


async def test_servers_pass_through_two_merges() -> None:
    child = _app("child", TREES, disabled_plugins=_installed_plugins())
    child.fastmcp.server("agent", endpoints="Trees.list_trees")
    middle = _app("middle", apps=[App(child, prefix="Leaf")])
    host = _app("host", HOST, apps=[App(middle, prefix="Middle", mcp={"agent": "agents"})])

    assert {route.owner for route in host.config.routes} == {"HostTrees", "MiddleLeafTrees"}
    async with Client(host.fastmcp.servers["agents"]) as client:
        assert [tool.name for tool in await client.list_tools()] == ["trees_list_trees"]
        result = await client.call_tool("trees_list_trees", {})
    assert result.structured_content == {"from": "child"}
