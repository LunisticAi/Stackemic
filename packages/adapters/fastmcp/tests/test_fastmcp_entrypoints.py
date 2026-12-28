from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastmcp import Client, FastMCP
from mcp.types import Icon, ToolAnnotations
from stackemic import GET, POST, BaseModel, DownloadFile, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.fastmcp.runtime.body_limit import BodyLimitMiddleware
from stackemic.adapters.sdk import resolve_endpoint_definitions
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.plugins.sdk import PluginContribution
from stackemic.tooling.testing.helpers import testing_database_for
from stackemic.websocket import WEBSOCKET, WebSocketConnection
from starlette.routing import Match
from typer.testing import CliRunner


@pytest.mark.asyncio
async def test_mcp_builder_extends_shared_endpoint_selection() -> None:
    api, _ = _app("mcp-extend")
    server = api.fastmcp.server(
        "special",
        endpoints=["User.list"],
        extend={"User.list": {"name": "users.inspect"}},
        transports=("in-process",),
    )
    assert [tool.name for tool in await server.list_tools()] == ["users_inspect"]


@pytest.mark.asyncio
async def test_mcp_common_applies_before_extend() -> None:
    api, _ = _app("mcp-common")
    server = api.fastmcp.server(
        "special",
        endpoints=["User.list"],
        common={
            "User.list": {
                "name": "users.common",
                "summary": "Common summary.",
                "tags": ["shared"],
            }
        },
        extend={"User.list": {"name": "users.inspect", "tags": ["mcp"]}},
        transports=("in-process",),
    )
    (tool,) = await server.list_tools()
    assert tool.name == "users_inspect"
    assert tool.description.startswith("Common summary.")
    assert {"shared", "mcp"} <= set(tool.tags)
    with pytest.raises(TypeError, match="native to the mcp adapter"):
        api.fastmcp.server(
            "invalid",
            endpoints=["User.list"],
            common={"User.list": {"tool": True}},
            transports=("in-process",),
        )


@pytest.mark.asyncio
async def test_long_tool_name_warns_at_the_server_definition_and_still_publishes() -> None:
    from stackemic.adapters.fastmcp import MCPNameWarning

    api, _ = _app("mcp-long-name")
    long_name = "users.inspect_every_account_in_the_whole_workspace"
    with pytest.warns(MCPNameWarning, match="more than 32") as caught:
        server = api.fastmcp.server(
            "special",
            endpoints={"User.list": {"name": long_name}},
            transports=("in-process",),
        )

    name_warnings = [warning for warning in caught if warning.category is MCPNameWarning]
    assert [warning.filename for warning in name_warnings] == [__file__]
    assert "endpoint 'User.list'" in str(name_warnings[0].message)
    assert [tool.name for tool in await server.list_tools()] == [long_name.replace(".", "_")]


def test_portable_tool_names_do_not_warn() -> None:
    import warnings

    from stackemic.adapters.fastmcp import MCPNameWarning

    api, _ = _app("mcp-portable-name")
    with warnings.catch_warnings():
        warnings.simplefilter("error", MCPNameWarning)
        api.fastmcp.server("special", transports=("in-process",))


def test_tool_name_warning_can_be_an_error_with_the_standard_filters() -> None:
    import warnings

    from stackemic.adapters.fastmcp import MCPNameWarning

    api, _ = _app("mcp-strict-name")
    with warnings.catch_warnings():
        warnings.simplefilter("error", MCPNameWarning)
        with pytest.raises(MCPNameWarning, match="does not start with a lowercase letter"):
            api.fastmcp.server(
                "special",
                endpoints={"User.list": {"name": "3d.render"}},
                transports=("in-process",),
            )


@pytest.mark.asyncio
async def test_listed_names_pass_the_strictest_client_rule_with_a_prefixed_server_key() -> None:
    """Claude Code and Codex send mcp__<key>__<tool>; the rule is ^[a-zA-Z0-9_-]{1,64}$."""

    import re

    from stackemic.adapters.sdk.mcp_names import MCP_SERVER_KEY_MAX_LENGTH

    class KnowledgeBase(Stack(BaseModel)):
        __tablename__ = "conformance_knowledge_bases"

        @GET("")
        def search_everything(self) -> dict[str, bool]:
            return {"ok": True}

        @POST("")
        def rebuild(self) -> dict[str, bool]:
            return {"ok": True}

    api = Stackemic(
        "conformance",
        stacks=[KnowledgeBase],
        database=testing_database_for([KnowledgeBase]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )
    server = api.fastmcp.server(
        "special",
        endpoints=[
            "KnowledgeBase.search_everything",
            {
                "KnowledgeBase.rebuild": {
                    "name": "knowledge-bases.rebuild",
                    "prompt": True,
                    "tool": True,
                }
            },
        ],
        transports=("in-process",),
    )
    async with Client(server) as client:
        names = [tool.name for tool in await client.list_tools()]
        names += [prompt.name for prompt in await client.list_prompts()]

    key = "k" * MCP_SERVER_KEY_MAX_LENGTH
    client_rule = re.compile(r"[a-zA-Z0-9_-]{1,64}")
    assert sorted(names) == [
        "knowledge_bases_rebuild",
        "knowledge_bases_rebuild",
        "knowledgebase_search_everything",
    ]
    for name in names:
        assert re.fullmatch(r"[a-z][a-z0-9_]*", name), name
        assert client_rule.fullmatch(f"mcp__{key}__{name}"), name
        assert client_rule.fullmatch(f"mcp_{key}_{name}"), name


def _app(name: str = "entrypoints", transports=("in-process",)):
    class User(Stack(BaseModel)):
        __tablename__ = f"{name}_users"

        @GET("")
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        name,
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )
    return app, User


@pytest.mark.asyncio
async def test_server_instructions_default_to_stack_documentation() -> None:
    class Task(Stack(BaseModel)):
        """Task Stack overview."""

        __tablename__ = "mcp_cli_shared_documentation_task"

        @GET("", auth=False)
        def list(self, done: bool | None = None) -> dict[str, bool | None]:
            """List tasks.

            Return tasks for the given completion filter.

            Args:
                done: Completion filter. Omit for all tasks.
            """
            return {"done": done}

    class Project(Stack(BaseModel)):
        """Project Stack overview."""

        __tablename__ = "mcp_cli_shared_documentation_project"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            """List projects."""
            return {"ok": True}

    app = Stackemic(
        "shared-documentation",
        stacks=[Task, Project],
        database=testing_database_for([Task, Project]),
        adapters=[TyperAdapter(), FastMCPAdapter()],
    )
    cli = app.typer.application(
        "operator",
        endpoints={
            "Task.list": {
                "description": "Return only open tasks.",
                "arguments": {"done": {"hidden": True, "default": False}},
            },
        },
    )
    server = app.fastmcp.server()
    tools = {tool.name: tool for tool in await server.list_tools()}
    stack_ids = {spec.name: spec.id for spec in app.config.stacks.values()}
    overviews = {"Task": "Task Stack overview.", "Project": "Project Stack overview."}
    # The default selection follows the graph route order, which orders routes by
    # their Stack identity, not by the order of `stacks=[...]`.
    owners = dict.fromkeys(route.stack_name for route in app.config.iter_routes())
    assert server.instructions == "\n\n".join(
        f"## {stack_ids[name]}\n\n{overviews[name]}" for name in owners
    )
    assert "Task Stack overview." in CliRunner().invoke(cli, ["--help"]).output
    cli_help = CliRunner().invoke(cli, ["task", "list", "--help"]).output
    assert "List tasks." in cli_help and "Return only open tasks." in cli_help
    assert "--done" not in cli_help
    assert tools["task_list"].description == (
        "List tasks.\n\nReturn tasks for the given completion filter."
    )
    assert tools["task_list"].parameters["properties"]["done"]["description"] == (
        "Completion filter. Omit for all tasks."
    )
    assert "Task Stack overview." not in tools["task_list"].description
    explicit = app.fastmcp.server(
        "explicit", endpoints=["Task.list"], instructions="Server-specific instructions."
    )
    assert explicit.instructions == "Server-specific instructions."
    single = app.fastmcp.server("single", endpoints=["Task.list"])
    assert single.instructions == "Task Stack overview."
    disabled = app.fastmcp.server("disabled", instructions=None)
    assert disabled.instructions is None


def test_explicit_empty_membership_publishes_no_components() -> None:
    app, _user = _app("entrypoints-empty")

    assert "mcp" not in app.interface_surfaces_resolved
    app.fastmcp.server("empty", endpoints=[])

    assert not app.outputs["fastmcp"].target.servers["empty"]._local_provider._components
    assert app.fastmcp.names() == ("empty",)


@pytest.mark.asyncio
async def test_explicit_membership_registers_managed_endpoint_without_decorator() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_unmarked_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-unmarked",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )

    server = app.fastmcp.server("unmarked", endpoints=["User.list"])

    assert "user_list" in {tool.name for tool in await server.list_tools()}


@pytest.mark.asyncio
async def test_omitted_membership_projects_all_tools_and_inherits_app_name() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_omitted_users"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

        @GET("hidden", auth=False)
        def hidden(self) -> dict[str, bool]:
            return {"hidden": True}

    app = Stackemic(
        "entrypoints-mcp-omitted",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )

    server = app.fastmcp.server()

    assert server.name == "entrypoints-mcp-omitted"
    tool_names = {tool.name for tool in await server.list_tools()}
    assert "user_list" in tool_names
    assert "user_hidden" in tool_names
    assert app.fastmcp.names() == ("entrypoints-mcp-omitted",)
    exported = tuple(app._adapter_applications.values())
    assert len(exported) == 1
    assert exported[0].target is server
    assert exported[0].interface_name == "mcp"


def test_omitted_mcp_membership_without_managed_endpoints_is_empty() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_no_endpoints_users"

    app = Stackemic(
        "entrypoints-mcp-no-endpoints",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )

    server = app.fastmcp.server()

    assert not server._local_provider._components
    assert app.fastmcp.names() == ("entrypoints-mcp-no-endpoints",)


def test_default_name_is_owner_and_named_server_is_independent() -> None:
    app, _ = _app("entrypoints-mcp-owner")
    assert app.fastmcp.server(endpoints=[], transports=("in-process",)).name == app.name
    assert (
        app.fastmcp.server("operator", endpoints=[], transports=("in-process",)).name == "operator"
    )
    assert app.fastmcp.names() == (app.name, "operator")


def test_resource_role_dictionary_counts_as_explicit_membership() -> None:
    app, _user = _app("entrypoints-specialized")

    server = app.fastmcp.server(
        "specialized",
        endpoints={"User.list": {"resource": "stackemic://users"}},
    )

    identities = tuple(server._local_provider._components)
    assert any(key.startswith("resource:stackemic://users") for key in identities)
    assert app.fastmcp.names() == ("specialized",)


@pytest.mark.asyncio
async def test_tool_content_override_stays_in_stackemic_registration() -> None:
    app, _user = _app("entrypoints-tool-content")

    server = app.fastmcp.server(
        "tool-content",
        endpoints={
            "User.list": {
                "tool_content": {"decomposition": "never", "encoding": "json"},
            }
        },
        access="public",
    )

    async with Client(server) as client:
        result = await client.call_tool("user_list", {})
        templates = await client.list_resource_templates()

    assert result.content[0].text == '{"ok":true}'
    assert templates == []


@pytest.mark.asyncio
async def test_mcp_stack_membership_and_endpoint_overrides_form_an_explicit_union() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_stack_users"

        @GET("", auth=False)
        def list(self) -> dict[str, str]:
            return {"surface": "users"}

    class Order(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_stack_orders"

        @GET("", auth=False)
        def list(self) -> dict[str, str]:
            return {"surface": "orders"}

    app = Stackemic(
        "entrypoints-mcp-stack-membership",
        stacks=[User, Order],
        database=testing_database_for([User, Order]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )

    server = app.fastmcp.server(
        "support",
        endpoints=["User.*", {"User.list": {"name": "people"}}, {"Order.list": {"name": "orders"}}],
        access="public",
    )

    assert {tool.name for tool in await server.list_tools()} == {"people", "orders"}
    managed_routes = app.outputs["fastmcp"].context.routes
    assert app.outputs["fastmcp"].metadata["servers"]["support"]["routes"] == [
        route.id for route in managed_routes
    ]


@pytest.mark.asyncio
async def test_the_startup_report_leaves_out_a_disabled_endpoint() -> None:
    class Ticket(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_disabled_tickets"

        @GET("")
        def list(self) -> dict[str, str]:
            return {}

        @POST("")
        def create(self) -> dict[str, str]:
            return {}

    app = Stackemic(
        "entrypoints-mcp-disabled",
        stacks=[Ticket],
        database=testing_database_for([Ticket]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )

    server = app.fastmcp.server(
        "support",
        endpoints=["Ticket.*", {"Ticket.create": {"enabled": False, "access": "required"}}],
        access="public",
    )

    assert [tool.name for tool in await server.list_tools()] == ["ticket_list"]
    generated = app.outputs["fastmcp"].target.generated_clients["support"]
    assert generated.installed_auth == "public"  # A disabled endpoint asks for no credential.
    published = app.outputs["fastmcp"].metadata["servers"]["support"]
    listed = [route.id for route in app.outputs["fastmcp"].context.routes if "list" in route.id]
    assert published["routes"] == published["public_routes"] == listed


def test_mcp_rejects_repeated_endpoint_references_before_publication() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_repeated_users"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return []

    app = Stackemic(
        "entrypoints-mcp-repeated",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )
    projection = app.outputs["fastmcp"].projection
    route_id = app.outputs["fastmcp"].context.routes[0].id

    with pytest.raises(ValueError, match="Duplicate"):
        app.fastmcp.server(
            "repeated",
            endpoints={
                route_id: {"name": "first"},
                "User.list": {"name": "second"},
            },
        )

    assert "repeated" not in app.fastmcp.names()
    assert app.outputs["fastmcp"].projection == projection


def test_mcp_rejects_websocket_routes_before_publication() -> None:
    class Events(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_websocket_events"

        @WEBSOCKET("stream")
        async def stream(self, websocket: WebSocketConnection) -> None:
            await websocket.close()

    app = Stackemic(
        "entrypoints-mcp-websocket",
        stacks=[Events],
        database=testing_database_for([Events]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )
    projection = app.outputs["fastmcp"].projection

    with pytest.raises(ValueError, match="WebSocket"):
        app.fastmcp.server("events")

    assert "events" not in app.fastmcp.names()
    assert app.outputs["fastmcp"].projection == projection


def test_mcp_rejects_file_routes_before_publication() -> None:
    class Renders(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_file_renders"

        @GET("artifact")
        def artifact(self) -> DownloadFile:
            return DownloadFile.from_bytes(b"mp4", filename="deck.mp4")

    app = Stackemic(
        "entrypoints-mcp-file",
        stacks=[Renders],
        database=testing_database_for([Renders]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )
    projection = app.outputs["fastmcp"].projection

    with pytest.raises(ValueError, match="cannot select file route"):
        app.fastmcp.server("renders")

    assert "renders" not in app.fastmcp.names()
    assert app.outputs["fastmcp"].projection == projection


def test_mcp_stack_membership_rejects_unknown_or_ambiguous_names() -> None:
    class First(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_stack_first"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return []

    class Second(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_stack_second"

        @GET("")
        def list(self) -> list[dict[str, str]]:
            return []

    First.__name__ = "Shared"
    Second.__name__ = "Shared"
    app = Stackemic(
        "entrypoints-mcp-stack-errors",
        stacks=[First, Second],
        database=testing_database_for([First, Second]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )

    with pytest.raises(ValueError, match="Unknown"):
        app.fastmcp.server("missing", endpoints="absent.*")
    with pytest.raises(ValueError, match="Ambiguous"):
        app.fastmcp.server("ambiguous", endpoints="Shared.*")


def test_server_auth_is_forwarded_to_native_fastmcp() -> None:
    app, _user = _app("entrypoints-auth")
    native_auth = object()

    server = app.fastmcp.server(
        "native", endpoints=[], auth=native_auth, transports=("in-process",)
    )

    assert server.auth is native_auth


def _issue(account: str | None) -> dict[str, str]:
    return {"Authorization": "Bearer x"}


def _runtime_mount(app: Stackemic, server: str):
    return next(
        mount
        for mount in app.outputs["fastmcp"].runtime_mounts
        if mount.metadata["server"] == server
    )


def test_server_credential_reaches_the_runtime_mount() -> None:
    app, _user = _app("entrypoints-credential")

    app.fastmcp.server("own", endpoints=[], credential=_issue, transports=("stdio",))

    assert _runtime_mount(app, "own").credential is _issue
    assert app.outputs["fastmcp"].target.runtime_mounts[0].credential is _issue


def test_server_credential_must_be_callable() -> None:
    app, _user = _app("entrypoints-credential-type")

    with pytest.raises(TypeError, match="credential must be a function"):
        app.fastmcp.server("own", endpoints=[], credential="token")


def test_server_credential_is_not_in_the_metadata() -> None:
    app, _user = _app("entrypoints-credential-metadata")

    app.fastmcp.server("own", endpoints=[], credential=_issue, transports=("stdio",))

    assert "credential" not in _runtime_mount(app, "own").metadata
    assert "credential" not in app.outputs["fastmcp"].metadata["servers"]["own"]


def test_server_rejects_unknown_and_framework_owned_native_options() -> None:
    app, _user = _app("entrypoints-server-options")

    with pytest.raises(TypeError, match="unsupported: kwargs"):
        app.fastmcp.server("unknown", endpoints=[], kwargs={})
    with pytest.raises(ValueError, match="framework-owned"):
        app.fastmcp.server("managed", endpoints=[], on_duplicate="warn")
    with pytest.raises(ValueError, match="framework-owned.*strict_input_validation"):
        app.fastmcp.server("strict", endpoints=[], strict_input_validation=True)


def test_server_never_validates_tool_input_before_stackemic(monkeypatch) -> None:
    import fastmcp

    monkeypatch.setattr(fastmcp.settings, "strict_input_validation", True)
    app, _user = _app("entrypoints-strict-input")

    server = app.fastmcp.server("lenient", endpoints=[], transports=("in-process",))

    assert server.strict_input_validation is False


@pytest.mark.asyncio
async def test_argument_dictionaries_hide_bind_and_rename_managed_arguments() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_arguments_users"

        @GET("", auth=False)
        def lookup(self, query: str, tenant_id: int) -> dict[str, object]:
            return {"query": query, "tenant_id": tenant_id}

    app = Stackemic(
        "entrypoints-mcp-arguments",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )
    server = app.fastmcp.server(
        "support",
        endpoints={
            "User.lookup": {
                "name": "lookup",
                "arguments": {
                    "query": {"name": "text"},
                    "tenant_id": {"hidden": True, "default": 7},
                },
            }
        },
        access="public",
    )

    async with Client(server) as client:
        listed = await client.list_tools()
        assert listed[0].inputSchema["properties"].keys() == {"text"}
        result = await client.call_tool("lookup", {"text": "Ada"})
        override = await client.call_tool(
            "lookup", {"text": "Ada", "tenant_id": 9}, raise_on_error=False
        )

    assert result.data == {"query": "Ada", "tenant_id": 7}
    assert override.is_error


@pytest.mark.asyncio
async def test_hidden_factory_runs_once_per_invocation_without_session_leak() -> None:
    factory_calls: list[int] = []

    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_argument_factory_users"

        @GET("", auth=False)
        def lookup(self, tenant_id: int) -> dict[str, int]:
            return {"tenant_id": tenant_id}

    app = Stackemic(
        "entrypoints-mcp-argument-factory",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )

    def current_tenant() -> int:
        value = len(factory_calls) + 1
        factory_calls.append(value)
        return value

    server = app.fastmcp.server(
        "support",
        endpoints={
            "User.lookup": {
                "arguments": {"tenant_id": {"hidden": True, "default_factory": current_tenant}}
            }
        },
        access="public",
    )

    async with Client(server) as first_client:
        first = await first_client.call_tool("user_lookup", {})
        second = await first_client.call_tool("user_lookup", {})
    async with Client(server) as second_client:
        third = await second_client.call_tool("user_lookup", {})

    assert [first.data, second.data, third.data] == [
        {"tenant_id": 1},
        {"tenant_id": 2},
        {"tenant_id": 3},
    ]
    assert factory_calls == [1, 2, 3]


def test_hidden_constant_is_validated_before_publication() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_argument_invalid_users"

        @GET("")
        def lookup(self, tenant_id: int) -> dict[str, int]:
            return {"tenant_id": tenant_id}

    app = Stackemic(
        "entrypoints-mcp-argument-invalid",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )

    with pytest.raises(ValueError, match="Invalid default for argument 'tenant_id'"):
        app.fastmcp.server(
            "invalid",
            endpoints={
                "User.lookup": {
                    "arguments": {"tenant_id": {"hidden": True, "default": "not-an-integer"}}
                }
            },
        )
    assert app.fastmcp.names() == ()


@pytest.mark.asyncio
async def test_factory_failure_happens_before_managed_endpoint_invocation() -> None:
    calls: list[int] = []

    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_mcp_argument_factory_invalid_users"

        @GET("", auth=False)
        def lookup(self, tenant_id: int) -> dict[str, int]:
            calls.append(tenant_id)
            return {"tenant_id": tenant_id}

    app = Stackemic(
        "entrypoints-mcp-argument-factory-invalid",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )

    def invalid_factory() -> object:
        return "invalid"

    server = app.fastmcp.server(
        "invalid",
        endpoints={
            "User.lookup": {
                "arguments": {"tenant_id": {"hidden": True, "default_factory": invalid_factory}}
            }
        },
        access="public",
    )

    async with Client(server) as client:
        result = await client.call_tool("user_lookup", {}, raise_on_error=False)

    assert result.is_error
    assert calls == []


def test_unknown_argument_names_are_rejected_before_publication() -> None:
    app, _user = _app("entrypoints-mcp-argument-unknown")

    with pytest.raises(ValueError, match="unknown argument"):
        app.fastmcp.server(
            "invalid",
            endpoints={
                "User.list": {"arguments": {"missing": {"hidden": True, "default": "value"}}}
            },
        )
    assert app.fastmcp.names() == ()


@pytest.mark.asyncio
async def test_retired_transform_and_exclusion_inputs_are_rejected() -> None:
    app, _user = _app("entrypoints-mcp-exclude-compat")

    with pytest.raises(TypeError, match="unknown option"):
        app.fastmcp.server(
            "compat",
            endpoints={"User.list": {"exclude_args": ("anything",)}},
        )
    with pytest.raises(TypeError, match="unknown option"):
        app.fastmcp.server(
            "transformed",
            endpoints={"User.list": {"native_options": {"transform_args": {}}}},
        )
    assert app.fastmcp.names() == ()


@pytest.mark.asyncio
async def test_native_components_remain_native_and_catalog_is_explicitly_managed_only() -> None:
    app, _user = _app("entrypoints-native-catalog")
    server = app.fastmcp.server("support", endpoints=["User.list"], access="public")

    assert isinstance(server, FastMCP)

    @server.tool(name="native.health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    assert {tool.name for tool in await server.list_tools()} == {"user_list", "native.health"}
    catalog = app.outputs["fastmcp"].metadata["servers"]["support"]
    assert catalog["catalog_scope"] == "managed"
    assert catalog["routes"] == [app.outputs["fastmcp"].context.routes[0].id]


@pytest.mark.asyncio
async def test_native_component_collision_with_managed_identity_fails_without_replacement() -> None:
    app, _user = _app("entrypoints-native-collision")
    server = app.fastmcp.server("support", endpoints=["User.list"], access="public")

    with pytest.raises(ValueError, match="Component already exists"):

        @server.tool(name="user_list")
        def replacement() -> dict[str, bool]:
            return {"native": True}

    async with Client(server) as client:
        result = await client.call_tool("user_list")

    assert result.data == {"ok": True}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "override", "expected"),
    [
        ("status", {}, {"readOnlyHint": True}),
        ("status", {"idempotentHint": True}, {"readOnlyHint": True, "idempotentHint": True}),
        ("status", {"readOnlyHint": False}, {"readOnlyHint": False}),
        ("create", {}, {"idempotentHint": False}),
        (
            "create",
            {"readOnlyHint": False},
            {"readOnlyHint": False, "idempotentHint": False},
        ),
        (
            "create",
            {"idempotentHint": True, "destructiveHint": False},
            {"destructiveHint": False, "idempotentHint": True},
        ),
    ],
)
async def test_native_tools_keep_route_annotation_defaults_and_explicit_overrides(
    method: str, override: dict[str, bool], expected: dict[str, bool]
) -> None:
    class Workspace(Stack(BaseModel)):
        __tablename__ = "entrypoints_annotation_workspace"

        @GET("", auth=False)
        def status(self) -> dict[str, bool]:
            return {"ok": True}

        @POST("", auth=False)
        def create(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "entrypoints-annotation-defaults",
        stacks=[Workspace],
        database=testing_database_for([Workspace]),
        adapters=[FastMCPAdapter()],
    )
    endpoints = (
        {f"Workspace.{method}": {"annotations": override}} if override else [f"Workspace.{method}"]
    )
    original = deepcopy(endpoints)
    server = app.fastmcp.server("native", endpoints=endpoints, access="public")

    tools = {tool.name: tool for tool in await server.list_tools()}
    assert len(tools) == 1
    annotations = tools[f"workspace_{method}"].annotations
    assert annotations is not None
    for hint, value in expected.items():
        assert getattr(annotations, hint) is value
    assert endpoints == original


def test_dictionary_native_options_preserve_icon_and_annotation_semantics() -> None:
    app, _user = _app("entrypoints-native")
    icon = Icon(src="https://example.test/icon.svg", mimeType="image/svg+xml")
    annotations = ToolAnnotations(readOnlyHint=True)

    server = app.fastmcp.server(
        "native",
        endpoints={
            "User.list": {
                "name": "users.search",
                "icons": [{"src": "https://example.test/icon.svg", "mimeType": "image/svg+xml"}],
                "annotations": {"readOnlyHint": True},
                "output_schema": {"type": "object"},
                "run_in_thread": False,
                "tool_content": {"decomposition": "never"},
            }
        },
        access="public",
    )
    tool = next(
        value
        for key, value in server._local_provider._components.items()
        if key.startswith("tool:users_search")
    )

    assert tool.icons == [icon]
    assert tool.annotations == annotations
    assert tool.output_schema == {"type": "object"}
    assert tool.run_in_thread is False


def test_dictionary_native_options_preserve_live_callables() -> None:
    app, _user = _app("entrypoints-native-callables")

    def serializer(value: object) -> str:
        return str(value)

    def auth(_context: object) -> bool:
        return True

    server = app.fastmcp.server(
        "native",
        endpoints={
            "User.list": {
                "name": "callable-tool",
                "serializer": serializer,
                "auth": auth,
            }
        },
        access="public",
    )
    tool = next(
        value
        for key, value in server._local_provider._components.items()
        if key.startswith("tool:callable_tool")
    )

    assert tool.serializer is serializer
    assert tool.auth is auth


def test_explicit_none_output_schema_is_not_replaced_by_fastmcp_notset() -> None:
    app, _user = _app("entrypoints-output-schema")

    server = app.fastmcp.server(
        "native",
        endpoints={"User.list": {"output_schema": None}},
        access="public",
    )
    tool = next(
        value
        for key, value in server._local_provider._components.items()
        if key.startswith("tool:user_list")
    )

    assert tool.output_schema is None


@pytest.mark.asyncio
async def test_disabled_tool_keeps_an_accurate_hidden_component() -> None:
    app, _user = _app("entrypoints-tool-metadata")

    server = app.fastmcp.server(
        "native",
        endpoints={
            "User.list": {
                "name": "metadata-tool",
                "description": "Native tool metadata",
                "enabled": False,
            }
        },
        access="public",
    )

    tool = next(
        value
        for key, value in server._local_provider._components.items()
        if key.startswith("tool:metadata_tool")
    )
    assert tool.description == "Native tool metadata"
    assert await server.list_tools() == []
    assert await server.list_resource_templates() == []
    assert await server.get_tool("metadata_tool") is None


@pytest.mark.asyncio
async def test_snapshot_resource_is_infrastructure_not_application_endpoint() -> None:
    app, _user = _app("entrypoints-snapshot-infrastructure")

    server = app.fastmcp.server(
        "native",
        endpoints=["User.list"],
        access="public",
    )

    assert [tool.name for tool in await server.list_tools()] == ["user_list"]
    output = app.outputs["fastmcp"]
    infrastructure = output.metadata["servers"]["native"]["infrastructure"]
    assert infrastructure == [
        {
            "namespace": "stackemic",
            "kind": "infrastructure",
            "purpose": "tool-result-snapshot-reader",
            "surface": "resource-template",
            "uri_template": ("stackemic://tool-results/{snapshot_id}{?path,page,page_size}"),
        }
    ]
    from stackemic.adapters.sdk import AdapterDocumentationContext

    context = AdapterDocumentationContext(
        artifacts={},
        openapi={},
        route_endpoint_ids={route.id: route.id for route in app.config.iter_routes()},
        runtime_origin=None,
        plugin_applications={},
    )
    document = output.documentation.project(context).document
    entities = [entity for entity in document["entities"] if entity["origin"] == "infrastructure"]
    assert len(entities) == 1
    assert entities[0]["route_id"] is None
    assert entities[0]["native_contract"]["uriTemplate"] == infrastructure[0]["uri_template"]
    assert all(route.kind != "infrastructure" for route in output.projection.routes)


@pytest.mark.asyncio
async def test_disabled_prompt_keeps_an_accurate_hidden_component() -> None:
    class PromptStack(Stack(BaseModel)):
        __tablename__ = "entrypoints_prompt_metadata_users"

        @GET("")
        def greeting(self) -> list[str]:
            return ["hello"]

    app = Stackemic(
        "entrypoints-prompt-metadata",
        stacks=[PromptStack],
        database=testing_database_for([PromptStack]),
        adapters=[FastMCPAdapter()],
    )
    server = app.fastmcp.server(
        "native",
        endpoints={
            "PromptStack.greeting": {
                "prompt": True,
                "name": "metadata-prompt",
                "description": "Native prompt metadata",
                "enabled": False,
            }
        },
        access="public",
    )

    prompt = next(
        value
        for key, value in server._local_provider._components.items()
        if key.startswith("prompt:metadata_prompt")
    )
    assert prompt.description == "Native prompt metadata"
    assert await server.list_prompts() == []
    assert await server.get_prompt("metadata_prompt") is None


@pytest.mark.asyncio
async def test_disabled_resource_keeps_an_accurate_hidden_component() -> None:
    app, _user = _app("entrypoints-resource-metadata")

    server = app.fastmcp.server(
        "native",
        endpoints={
            "User.list": {
                "resource": "stackemic://metadata-resource",
                "name": "metadata-resource",
                "mime_type": "application/json",
                "enabled": False,
            }
        },
        access="public",
    )

    resource = next(
        value
        for key, value in server._local_provider._components.items()
        if key.startswith("resource:stackemic://metadata-resource")
    )
    assert str(resource.uri) == "stackemic://metadata-resource"
    assert resource.name == "metadata_resource"
    assert resource.mime_type == "application/json"
    assert await server.list_resources() == []
    assert await server.get_resource("stackemic://metadata-resource") is None


def test_retired_metadata_instances_and_native_option_wrappers_are_rejected() -> None:
    app, _user = _app("entrypoints-metadata-conflicts")

    with pytest.raises(TypeError, match="unknown option"):
        app.fastmcp.server(
            "prompt-conflict",
            endpoints={"User.list": {"prompt": True, "metadata": {"name": "prompt"}}},
            access="public",
        )
    with pytest.raises(TypeError, match="unknown option"):
        app.fastmcp.server(
            "resource-conflict",
            endpoints={
                "User.list": {"resource": "stackemic://x", "metadata": {"uri": "stackemic://x"}}
            },
            access="public",
        )
    with pytest.raises(TypeError, match="unknown option"):
        app.fastmcp.server(
            "name-conflict",
            endpoints={"User.list": {"prompt": True, "native_options": {"name": "other"}}},
            access="public",
        )
    assert app.fastmcp.names() == ()


@pytest.mark.asyncio
async def test_named_prompt_forwards_native_name_and_renders() -> None:
    class PromptStack(Stack(BaseModel)):
        __tablename__ = "entrypoints_prompt_users"

        @GET("")
        def greeting(self) -> list[str]:
            return ["hello"]

    app = Stackemic(
        "entrypoints-prompt",
        stacks=[PromptStack],
        database=testing_database_for([PromptStack]),
        adapters=[FastMCPAdapter()],
    )
    server = app.fastmcp.server(
        "prompts",
        endpoints={"PromptStack.greeting": {"prompt": True, "name": "greeting"}},
        access="public",
    )

    async with Client(server) as client:
        result = await client.get_prompt("greeting")

    assert result.messages[0].content.text == "hello"


@pytest.mark.asyncio
async def test_resource_template_uses_native_template_registration_and_invocation() -> None:
    class User(Stack(BaseModel)):
        __tablename__ = "entrypoints_resource_template_users"

        @GET("{user_id}")
        def read(self, user_id: str) -> dict[str, str]:
            return {"user_id": user_id}

    app = Stackemic(
        "entrypoints-resource-template",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )
    server = app.fastmcp.server(
        "support",
        endpoints={
            "User.read": {
                "resource": "stackemic://users/{user_id}",
                "name": "user-resource",
                "mime_type": "application/json",
            }
        },
        access="public",
    )

    templates = await server.list_resource_templates()
    assert [template.name for template in templates] == ["user_resource"]
    assert templates[0].uri_template == "stackemic://users/{user_id}"

    async with Client(server) as client:
        result = await client.read_resource("stackemic://users/42")

    assert result[0].text == '{"user_id": "42"}'


def test_failed_registration_does_not_publish_server() -> None:
    app, _user = _app("entrypoints-atomic")
    route_id = app.outputs["fastmcp"].context.routes[0].id

    with pytest.raises(ValueError, match="Duplicate"):
        app.fastmcp.server(
            "broken",
            endpoints={route_id: {"name": "user.list"}, "User.list": {"name": "user.list"}},
            access="public",
        )

    assert "broken" not in app.fastmcp.names()
    assert "broken" not in app.outputs["fastmcp"].target.servers


def test_mount_publication_failure_rolls_back_bundle(monkeypatch) -> None:
    app, _user = _app("entrypoints-mount-atomic")

    import stackemic.adapters.sdk as sdk

    def fail(*_args, **_kwargs):
        raise RuntimeError("mount publication failed")

    monkeypatch.setattr(sdk, "register_dynamic_adapter_mounts", fail)
    with pytest.raises(RuntimeError, match="mount publication failed"):
        app.fastmcp.server(
            "broken",
            endpoints=["User.list"],
            access="public",
        )

    assert "broken" not in app.fastmcp.names()
    assert "broken" not in app.outputs["fastmcp"].target.servers


def test_mount_collision_is_rejected_before_bundle_publication() -> None:
    app, user = _app("entrypoints-mount-collision", transports=("streamable-http",))
    from starlette.applications import Starlette

    app.app.mount("/mcp/broken", Starlette())
    with pytest.raises(ValueError, match="conflicts with host route"):
        app.fastmcp.server("broken", endpoints=["User.list"], access="public")

    assert "broken" not in app.outputs["fastmcp"].target.servers
    assert "broken" not in app.fastmcp.names()


def test_partial_mount_failure_rolls_back_primary_routes(monkeypatch) -> None:
    app, _user = _app("entrypoints-mount-rollback", transports=("streamable-http", "sse"))
    routes = app.app.routes
    initial_routes = list(routes)
    original_mount = app.app.mount
    calls = 0

    def mount(path, mounted_app, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("second mount failed")
        return original_mount(path, mounted_app, *args, **kwargs)

    monkeypatch.setattr(app.app, "mount", mount)
    with pytest.raises(RuntimeError, match="second mount failed"):
        app.fastmcp.server("broken", endpoints=["User.list"], access="public")

    assert routes == initial_routes
    assert not app.outputs["fastmcp"].mounts
    assert "broken" not in app.fastmcp.names()


def test_entrypoint_context_reuses_application_executor() -> None:
    app, _user = _app("entrypoints-executor")

    app.fastmcp.server("support", endpoints=["User.list"], access="public")

    assert app.outputs["fastmcp"].context.executor is app._executor


def test_run_uses_server_owned_http_launch_configuration(monkeypatch) -> None:
    app, _ = _app("entrypoints-run-http")
    server = app.fastmcp.server(
        "support",
        endpoints=["User.list"],
        access="public",
        transports=("streamable-http",),
        host="127.0.0.1",
        port=8123,
        show_banner=False,
        http_options={"log_level": "debug", "path": "/rpc"},
    )
    calls = []
    monkeypatch.setattr(server, "run", lambda **kwargs: calls.append(kwargs))
    app.fastmcp.run("support")
    [call] = calls
    middleware = call.pop("middleware")
    assert call == {
        "transport": "streamable-http",
        "show_banner": False,
        "host": "127.0.0.1",
        "port": 8123,
        "log_level": "debug",
        "path": "/rpc",
        "host_origin_protection": True,
    }
    assert [item.cls for item in middleware] == [BodyLimitMiddleware]


@pytest.mark.asyncio
async def test_run_async_uses_adapter_owned_stdio_configuration(monkeypatch) -> None:
    app, _ = _app("entrypoints-run-stdio")
    server = app.fastmcp.server(
        "support",
        endpoints=["User.list"],
        access="public",
        transports=("stdio",),
        show_banner=False,
        stdio_options={"log_level": "warning", "stateless": True},
    )
    calls: list[dict[str, object]] = []

    async def run_async(**kwargs: object) -> None:
        calls.append(kwargs)

    monkeypatch.setattr(server, "run_async", run_async)
    await app.fastmcp.run_async("support", transport="stdio")
    assert calls == [
        {
            "transport": "stdio",
            "show_banner": False,
            "log_level": "warning",
            "stateless": True,
        }
    ]


def test_http_app_uses_configured_app_options(monkeypatch) -> None:
    app, _ = _app("entrypoints-http-app")
    server = app.fastmcp.server(
        "support",
        endpoints=["User.list"],
        access="public",
        transports=("streamable-http",),
        http_app_options={"json_response": True, "retry_interval": 4},
    )
    calls: list[dict[str, object]] = []

    def http_app(**kwargs: object) -> object:
        calls.append(kwargs)
        return object()

    monkeypatch.setattr(server, "http_app", http_app)
    assert app.fastmcp.http_app("support") is not None
    [call] = calls
    middleware = call.pop("middleware")
    assert call == {
        "path": "/",
        "transport": "streamable-http",
        "json_response": True,
        "retry_interval": 4,
        "host_origin_protection": True,
    }
    assert [item.cls for item in middleware] == [BodyLimitMiddleware]
    assert middleware[0].kwargs == {"max_body_bytes": 1024 * 1024}


def _public_http_app(name: str):
    app, _ = _app(name)
    app.fastmcp.server(
        "support",
        endpoints=["User.list"],
        access="public",
        transports=("streamable-http",),
    )
    return app, app.fastmcp.http_app("support")


@pytest.mark.asyncio
async def test_http_app_refuses_a_foreign_host() -> None:
    _app_, http_app = _public_http_app("entrypoints-host-guard")
    transport = httpx.ASGITransport(app=http_app)
    headers = {"accept": "application/json, text/event-stream", "host": "evil.example"}
    async with http_app.router.lifespan_context(http_app):
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            response = await client.post("/", json={}, headers=headers)
    assert response.status_code == 421


@pytest.mark.asyncio
async def test_http_app_refuses_a_large_body() -> None:
    _app_, http_app = _public_http_app("entrypoints-body-limit")
    transport = httpx.ASGITransport(app=http_app)
    headers = {"accept": "application/json, text/event-stream"}
    oversized = b"x" * (1024 * 1024 + 1)

    async def chunks():
        yield oversized

    async with http_app.router.lifespan_context(http_app):
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            declared = await client.post("/", content=oversized, headers=headers)
            streamed = await client.post(
                "/", content=chunks(), headers={**headers, "content-type": "application/json"}
            )
    assert declared.status_code == 413
    assert streamed.status_code == 413


def test_native_launch_rejects_unconfigured_transport() -> None:
    app, _user = _app("entrypoints-run-invalid", transports=("in-process",))
    app.fastmcp.server(
        "support", endpoints=["User.list"], access="public", transports=("in-process",)
    )

    with pytest.raises(ValueError, match="not configured"):
        app.fastmcp.run("support", transport="stdio")

    with pytest.raises(ValueError, match="in-process"):
        app.fastmcp.run("support", transport="in-process")


def test_server_name_rejects_path_traversal_before_publication() -> None:
    app, _ = _app("entrypoints-path-safe")
    for name in (".", "..", "bad/name"):
        with pytest.raises(ValueError, match="path-safe"):
            app.fastmcp.server(name, endpoints=[])
    assert app.fastmcp.names() == ()


def test_named_transport_configuration_controls_membership_mounts_and_launch(monkeypatch) -> None:
    app, _ = _app("named-transports")
    support = app.fastmcp.server(
        "support",
        endpoints={"User.list": {}},
        access="public",
        mount="/agents",
        transports=("streamable-http",),
        port=8123,
    )
    admin = app.fastmcp.server(
        "admin", endpoints={}, access="required", transports=("stdio",), show_banner=False
    )
    assert [mount.path for mount in app.outputs["fastmcp"].mounts] == ["/agents/support"]
    assert [mount.path for mount in app.outputs["fastmcp"].runtime_mounts] == [
        "/_stackemic/runtime/mcp/admin"
    ]
    assert app.outputs["fastmcp"].surfaces[0].metadata["servers"] == ("support", "admin")
    assert app.outputs["fastmcp"].surfaces[0].metadata["transports"] == ("streamable-http", "stdio")
    assert set(app.outputs["fastmcp"].target.generated_clients["support"].transports) == {
        "streamable-http"
    }
    assert set(app.outputs["fastmcp"].target.generated_clients["admin"].transports) == {"stdio"}
    assert app.outputs["fastmcp"].metadata["servers"]["support"]["launch"]["port"] == 8123
    assert app.outputs["fastmcp"].metadata["servers"]["admin"]["launch"]["show_banner"] is False
    calls = []
    monkeypatch.setattr(support, "run", lambda **options: calls.append(options))
    monkeypatch.setattr(admin, "run", lambda **options: calls.append(options))
    app.fastmcp.run("support")
    app.fastmcp.run("admin")
    [http_call, stdio_call] = calls
    middleware = http_call.pop("middleware")
    assert [item.cls for item in middleware] == [BodyLimitMiddleware]
    assert http_call == {
        "transport": "streamable-http",
        "port": 8123,
        "host_origin_protection": True,
    }
    assert stdio_call == {"transport": "stdio", "show_banner": False}
    with pytest.raises(ValueError, match="not configured"):
        app.fastmcp.run("admin", transport="streamable-http")


def test_catalog_serializes_native_server_and_transport_options() -> None:
    app, _ = _app("native-catalog")
    event_store = object()
    icon = Icon(src="https://example.test/server.svg")
    server = app.fastmcp.server(
        "support",
        endpoints={},
        icons=[icon],
        transports=("streamable-http",),
        http_app_options={"event_store": event_store},
    )
    assert server.icons == [icon]
    output = app.outputs["fastmcp"]
    catalog = json.loads(json.dumps(output.metadata))
    assert catalog["servers"]["support"]["icons"][0]["src"] == icon.src
    for surface in output.surfaces:
        json.dumps(surface.metadata)


@pytest.mark.asyncio
async def test_disabled_prompt_does_not_hide_a_tool_in_same_server() -> None:
    app, _user = _app("mixed-visibility")
    server = app.fastmcp.server(
        "mixed",
        endpoints={
            "User.list": {
                "tool": {"name": "visible-tool"},
                "prompt": {"name": "hidden-prompt", "enabled": False},
            }
        },
        access="public",
    )
    async with Client(server) as client:
        assert "visible_tool" in {tool.name for tool in await client.list_tools()}
        assert "hidden_prompt" not in {prompt.name for prompt in await client.list_prompts()}


@pytest.mark.asyncio
async def test_named_servers_enforce_access_with_same_managed_executor() -> None:
    app, _user = _app("server-access")
    public = app.fastmcp.server(
        "admin-name-alone", endpoints={"User.list": {"name": "open"}}, access="public"
    )
    protected = app.fastmcp.server(
        "support-name-alone", endpoints={"User.list": {"name": "guarded"}}, access="required"
    )
    async with Client(public) as open_client, Client(protected) as guarded_client:
        assert "guarded" not in {tool.name for tool in await open_client.list_tools()}
        assert "open" not in {tool.name for tool in await guarded_client.list_tools()}
        assert not (await open_client.call_tool("open", {})).is_error
        denied = await guarded_client.call_tool("guarded", {}, raise_on_error=False)
        assert denied.is_error
    assert app.outputs["fastmcp"].context.executor is app._executor


@pytest.mark.asyncio
async def test_membership_resolves_ambiguous_methods_by_route_id() -> None:
    app, _user = _app("scoped-membership")
    route = next(route for route in app.config.routes if route.method_name == "list")
    second = replace(route, id=route.id + ":second-scope")
    ctx = SimpleNamespace(routes=(route, second))

    with pytest.raises(ValueError, match="Ambiguous"):
        resolve_endpoint_definitions(ctx, {"User.list": {}}, interface="mcp", surface_name="scoped")
    resolved = resolve_endpoint_definitions(
        ctx, {second.id: {}}, interface="mcp", surface_name="scoped"
    )
    assert [entry.route.id for entry in resolved] == [second.id]
    with pytest.raises(ValueError, match="Unknown"):
        resolve_endpoint_definitions(
            ctx, {"Missing.method": {}}, interface="mcp", surface_name="scoped"
        )


@pytest.mark.asyncio
async def test_in_process_server_owns_application_and_native_lifecycle() -> None:
    app, _user = _app("entrypoints-lifecycle")
    events: list[str] = []

    @asynccontextmanager
    async def native_lifespan(_server):
        events.append("native-start")
        yield {"native": True}
        events.append("native-stop")

    server = app.fastmcp.server(
        "support",
        endpoints=["User.list"],
        access="public",
        lifespan=native_lifespan,
    )

    assert app.runtime_state.status == "assembled"
    async with Client(server) as client:
        assert app.runtime_state.status == "ready"
        assert app.runtime_state.lifespan_active is True
        result = await client.call_tool("user_list")
        assert result.data == {"ok": True}
    assert app.runtime_state.status == "assembled"
    assert app.runtime_state.lifespan_active is False
    assert events == ["native-start", "native-stop"]


@pytest.mark.asyncio
async def test_overlapping_servers_share_application_lifecycle_lease() -> None:
    app, _user = _app(
        "entrypoints-overlap",
        transports=("in-process", "streamable-http", "sse", "stdio"),
    )
    first = app.fastmcp.server("first", endpoints=["User.list"], access="public")
    second = app.fastmcp.server("second", endpoints=["User.list"], access="public")

    first_ready = asyncio.Event()
    second_ready = asyncio.Event()
    release_first = asyncio.Event()
    release_second = asyncio.Event()

    async def first_session() -> None:
        async with Client(first) as client:
            first_ready.set()
            await release_first.wait()
            assert (await client.call_tool("user_list")).data == {"ok": True}

    async def second_session() -> None:
        await first_ready.wait()
        async with Client(second) as client:
            second_ready.set()
            await release_second.wait()
            assert (await client.call_tool("user_list")).data == {"ok": True}

    first_task = asyncio.create_task(first_session())
    second_task = asyncio.create_task(second_session())
    await second_ready.wait()
    release_first.set()
    await first_task
    assert app.runtime_state.status == "ready"
    release_second.set()
    await second_task
    assert app.runtime_state.status == "assembled"


@pytest.mark.asyncio
async def test_server_client_does_not_reenter_active_primary_lifespan() -> None:
    app, _user = _app("entrypoints-no-recursion")
    server = app.fastmcp.server("support", endpoints=["User.list"], access="public")

    async with app.app.router.lifespan_context(app.app):
        assert app.runtime_state.status == "ready"
        async with Client(server) as client:
            assert (await client.call_tool("user_list")).data == {"ok": True}
        assert app.runtime_state.status == "ready"
    assert app.runtime_state.status == "assembled"


@pytest.mark.asyncio
async def test_native_client_borrowing_primary_lifespan_dispatches_to_host_loop() -> None:
    app, _user = _app("entrypoints-borrowed-host-loop")
    server = app.fastmcp.server("support", endpoints=["User.list"], access="public")

    async def call_from_native_loop() -> dict[str, bool]:
        async with Client(server) as client:
            return (await client.call_tool("user_list", {})).data

    async with app.app.router.lifespan_context(app.app):
        result = await asyncio.to_thread(asyncio.run, call_from_native_loop())
        assert result == {"ok": True}
        assert app.runtime_state.lifespan_active is True

    assert app.runtime_state.lifespan_active is False


@pytest.mark.asyncio
async def test_native_client_managed_execution_uses_lifespan_resource_loop() -> None:
    class ResourcePlugin:
        name = "resource-loop"

        def __init__(self) -> None:
            self.ready: asyncio.Future[str] | None = None

        @asynccontextmanager
        async def lifespan(self, _app):
            loop = asyncio.get_running_loop()
            self.ready = loop.create_future()
            loop.call_later(0.01, self.ready.set_result, "ready")
            try:
                yield
            finally:
                if self.ready is not None and not self.ready.done():
                    self.ready.cancel()

        def build(self, _ctx):
            return PluginContribution(lifespan=(self.lifespan,))

    plugin = ResourcePlugin()

    class User(Stack(BaseModel)):
        __tablename__ = "native_resource_loop_users"

        @GET("")
        async def active(self) -> dict[str, str]:
            assert plugin.ready is not None
            return {"value": await plugin.ready}

    app = Stackemic(
        "native-resource-loop",
        stacks=[User],
        plugins=[plugin],
        database=testing_database_for([User]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
    )
    server = app.fastmcp.server("support", endpoints=["User.active"], access="public")

    async with Client(server) as client:
        result = await client.call_tool("user_active", {})

    assert result.data == {"value": "ready"}


def test_empty_membership_is_explicit() -> None:
    app, _ = _app("empty-endpoints")
    app.fastmcp.server("empty", endpoints=[])
    assert app.fastmcp.names() == ("empty",)


@pytest.mark.parametrize("collection", ["tools", "resources", "resource_templates", "prompts"])
def test_specialized_role_collections_are_rejected(collection: str) -> None:
    app, _ = _app("retired-" + collection)

    with pytest.raises(TypeError, match="use 'resource' or 'prompt=True'"):
        app.fastmcp.server("empty", **{collection: []})
    with pytest.raises(TypeError, match="use 'resource' or 'prompt=True'"):
        app.fastmcp.server("nested", endpoints=[], **{collection: []})

    assert app.fastmcp.names() == ()


def test_removed_nested_adapter_grammar_is_rejected() -> None:
    app, _user = _app("entrypoints-adapter-grammar")

    with pytest.raises(TypeError, match="unknown option 'adapters'"):
        app.fastmcp.server(
            "legacy",
            endpoints={"User.list": {"adapters": {"mcp": {"role": "tool"}}}},
            access="public",
        )

    assert app.fastmcp.names() == ()


def test_mcp_publication_failure_restores_owner_outputs_and_bundle(monkeypatch) -> None:
    app, _user = _app("entrypoints-mcp-publication-rollback", transports=("streamable-http",))
    import stackemic.adapters.fastmcp.runtime.entrypoints as mcp_entrypoints

    def fail(*_args, **_kwargs):
        raise RuntimeError("server publication failed")

    monkeypatch.setattr(mcp_entrypoints, "register_adapter_application", fail)
    before_routes = list(app.app.routes)
    before_projection = app.outputs["fastmcp"].projection
    before_mounts = app.outputs["fastmcp"].mounts

    with pytest.raises(RuntimeError, match="server publication failed"):
        app.fastmcp.server("broken", endpoints=["User.list"], access="public")

    assert "broken" not in app.fastmcp.names()
    assert "broken" not in app.outputs["fastmcp"].target.servers
    assert app.outputs["fastmcp"].projection is before_projection
    assert app.outputs["fastmcp"].mounts == before_mounts
    assert list(app.app.routes) == before_routes


def test_disabled_mcp_projection_rows_keep_catalog_visibility_false() -> None:
    app, _user = _app("entrypoints-mcp-disabled-projection")

    app.fastmcp.server(
        "support",
        endpoints={"User.list": {"enabled": False}},
        access="public",
    )

    rows = [
        row
        for row in app.outputs["fastmcp"].projection.routes
        if row.metadata.get("server") == "support"
    ]
    assert [row.visible for row in rows] == [False]
    assert rows[0].name == "user_list"
    assert rows[0].kind == "tool"


@pytest.mark.asyncio
async def test_adapter_documentation_matches_native_managed_components() -> None:
    import tomllib
    from pathlib import Path

    from stackemic.adapters.fastmcp.documentation import PACKAGE_REQUIREMENTS, create_documentation
    from stackemic.adapters.sdk import AdapterDocumentationContext, validate_adapter_documentation

    class Catalog(Stack(BaseModel)):
        __tablename__ = "native_documentation_catalog"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            raise AssertionError("Documentation must not invoke endpoints")

        @GET("{item_id}", auth=False)
        def read(self, item_id: str) -> dict[str, str]:
            raise AssertionError("Documentation must not invoke endpoints")

    app = Stackemic(
        "native-documentation",
        stacks=[Catalog],
        database=testing_database_for([Catalog]),
        adapters=[FastMCPAdapter()],
    )
    output = app.outputs["fastmcp"]
    contribution = create_documentation(output.context, output.target)
    context = AdapterDocumentationContext(
        artifacts={},
        openapi={},
        route_endpoint_ids={
            route.id: f"endpoint-{i}" for i, route in enumerate(app.config.iter_routes())
        },
        runtime_origin=None,
        plugin_applications={},
    )
    assert contribution.project(context).document["status"] == "unconfigured"
    first = app.fastmcp.server(
        "first",
        endpoints={
            "Catalog.list": {"tool": True, "prompt": True, "resource": "catalog://all"},
            "Catalog.read": {"tool": True, "resource": "catalog://items/{item_id}"},
        },
        access="public",
        transports=("in-process", "streamable-http"),
    )
    app.fastmcp.server(
        "second",
        endpoints={"Catalog.list": {"enabled": False}},
        access="public",
        transports=("in-process",),
        host="127.0.0.1",
        port=8123,
        show_banner=False,
        http_options={"log_level": "HTTP_SECRET_SENTINEL"},
        http_app_options={"json_response": True, "retry_interval": "HTTP_APP_SECRET_SENTINEL"},
        stdio_options={"log_level": "STDIO_SECRET_SENTINEL"},
    )
    document = validate_adapter_documentation(
        contribution.project(context).document,
        output_name="fastmcp",
        adapter_name="fastmcp",
        route_endpoint_ids=context.route_endpoint_ids,
        plugin_ids=(),
    )
    public_metadata = app.outputs["fastmcp"].metadata
    for sentinel in ("HTTP_SECRET_SENTINEL", "HTTP_APP_SECRET_SENTINEL", "STDIO_SECRET_SENTINEL"):
        assert sentinel not in str(public_metadata)
        assert sentinel not in str(document)
    assert public_metadata["servers"]["second"]["launch"] == {
        "host": "127.0.0.1",
        "port": 8123,
        "show_banner": False,
    }
    private_config = app.fastmcp._transports["second"]
    launch = app.fastmcp._launch_options("second", "streamable-http")
    assert launch.pop("middleware")[0].cls is BodyLimitMiddleware
    assert launch == {
        "log_level": "HTTP_SECRET_SENTINEL",
        "host": "127.0.0.1",
        "port": 8123,
        "show_banner": False,
        "host_origin_protection": True,
    }
    assert app.fastmcp._launch_options("second", "stdio") == {
        "log_level": "STDIO_SECRET_SENTINEL",
        "show_banner": False,
    }
    assert private_config.http_app_options == {
        "json_response": True,
        "retry_interval": "HTTP_APP_SECRET_SENTINEL",
    }
    assert {s["name"] for s in document["surfaces"]} == {"first", "second"}
    assert {e["kind"] for e in document["entities"]} == {
        "mcp.tool",
        "mcp.prompt",
        "mcp.resource",
        "mcp.resource-template",
    }
    assert len({e["id"] for e in document["entities"]}) == len(document["entities"])
    assert any(not e["enabled"] for e in document["entities"])
    assert any(
        e["origin"] == "infrastructure" and e["route_id"] is None for e in document["entities"]
    )
    serializers = {
        "tool": "to_mcp_tool",
        "prompt": "to_mcp_prompt",
        "resource": "to_mcp_resource",
        "resource_template": "to_mcp_template",
    }
    native = []
    for component in output.target.managed_components["first"]:
        role = component.mapping.kind if component.mapping is not None else "resource_template"
        native.append(
            getattr(component.component, serializers[role])().model_dump(
                mode="json", by_alias=True, exclude_none=True
            )
        )
    first_surface = next(s for s in document["surfaces"] if s["name"] == "first")
    mount_requirement = next(
        r for r in first_surface["requirements"] if r["title"] == "Primary HTTP mount"
    )
    assert mount_requirement["status"] == "satisfied"
    records = [e for e in document["entities"] if e["surface_id"] == first_surface["id"]]
    assert all(e["native_contract"] in native for e in records)
    assert any("outputSchema" in e["native_contract"] for e in records if e["kind"] == "mcp.tool")
    assert any("item_id" in example["placeholders"] for e in records for example in e["examples"])
    assert all(
        "{base_url}/mcp/first" in example["code"] for e in records for example in e["examples"]
    )
    async with Client(first) as client:
        discovered = [
            *(await client.list_tools()),
            *(await client.list_prompts()),
            *(await client.list_resources()),
            *(await client.list_resource_templates()),
        ]
        public = [
            item.model_dump(mode="json", by_alias=True, exclude_none=True) for item in discovered
        ]
        assert all(e["native_contract"] in public for e in records if e["enabled"])
    dependencies = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())[
        "project"
    ]["dependencies"]
    # Environment markers only choose the platforms that install a dependency.
    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet

    declared = [Requirement(text) for text in dependencies]
    assert {
        (p["distribution"], SpecifierSet(p["version_specifier"])) for p in PACKAGE_REQUIREMENTS
    } == {(requirement.name, requirement.specifier) for requirement in declared}


def test_documentation_handles_roll_back_on_publication_failure(monkeypatch) -> None:
    import stackemic.adapters.fastmcp.runtime.entrypoints as entrypoints
    from stackemic.adapters.fastmcp.documentation import create_documentation
    from stackemic.adapters.sdk import AdapterDocumentationContext

    app, _ = _app("documentation-rollback")
    output = app.outputs["fastmcp"]
    context = AdapterDocumentationContext(
        artifacts={},
        openapi={},
        route_endpoint_ids={route.id: "endpoint" for route in app.config.iter_routes()},
        runtime_origin=None,
        plugin_applications={},
    )
    contribution = create_documentation(output.context, output.target)
    app.fastmcp.server("good", endpoints=["User.list"], access="public", transports=("in-process",))
    before = contribution.project(context).document
    handles = dict(output.target.managed_components)

    def fail(**kwargs):
        raise RuntimeError("publication failed")

    monkeypatch.setattr(entrypoints, "register_adapter_application", fail)
    with pytest.raises(RuntimeError, match="publication failed"):
        app.fastmcp.server(
            "bad", endpoints=["User.list"], access="public", transports=("in-process",)
        )
    assert output.target.managed_components == handles
    assert contribution.project(context).document == before


SHARED_COMMON = {
    "Task.list": {
        "summary": "Shared summary.",
        "description": {"append": "Shared body."},
        "tags": ["shared", "tasks"],
    }
}


@pytest.mark.asyncio
async def test_common_dictionary_is_identical_on_cli_and_mcp() -> None:
    class Task(Stack(BaseModel)):
        __tablename__ = "mcp_cli_common_identity_task"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "common-identity",
        stacks=[Task],
        database=testing_database_for([Task]),
        adapters=[TyperAdapter(), FastMCPAdapter()],
    )
    app.typer.application("operator", endpoints=["Task.list"], common=SHARED_COMMON)
    server = app.fastmcp.server(
        "tools", endpoints=["Task.list"], common=SHARED_COMMON, transports=("in-process",)
    )
    (mapping,) = app.typer._bundle.application_mappings["operator"]
    (tool,) = await server.list_tools()
    assert mapping.tags == ("shared", "tasks")
    assert {"shared", "tasks"} <= set(tool.tags)
    assert tool.description == "Shared summary.\n\nShared body."
    assert mapping.description == tool.description


@pytest.mark.asyncio
async def test_server_records_initialized_sessions() -> None:
    from stackemic.adapters.fastmcp.runtime.servers import build_one_fastmcp_server

    built = build_one_fastmcp_server(SimpleNamespace(), SimpleNamespace(server="sessions"), ())
    assert len(built.sessions._sessions) == 0

    # ping is not a 2026-07-28 request, so this test uses the handshake era.
    async with Client(built.server, mode="legacy") as client:
        await client.ping()
        assert len(built.sessions._sessions) == 1


def test_default_transports_reach_the_sse_app() -> None:
    api, _ = _app("mcp-sse-mount")
    api.fastmcp.server("special", transports=("streamable-http", "sse"))

    def mounted_at(path: str) -> str:
        scope = {"type": "http", "method": "GET", "path": path, "root_path": "", "headers": []}
        return next(
            route.path for route in api.app.routes if route.matches(scope)[0] is Match.FULL
        )

    assert mounted_at("/mcp/special/sse") == "/mcp/special/sse"
    assert mounted_at("/mcp/special/sse/messages/") == "/mcp/special/sse"
    assert mounted_at("/mcp/special") == "/mcp/special"
