"""Integration tests for plural adapter runtime outputs."""

from __future__ import annotations

import asyncio
import importlib
import json
import socket
import threading
import time
from contextlib import contextmanager

import pytest
import toon_format
from mcp.shared.exceptions import MCPError
from mcp.types import ResourceLink
from stackemic import GET, POST, BaseModel, Model, Stack, Stackemic
from stackemic.errors import ValidationError
from stackemic.tooling.testing.helpers import StackemicTestClient, testing_database_for

from ._entrypoints import bind_mcp


def _decode_tool_result(result):
    assert len(result.content) == 1
    assert result.content[0].type == "text"
    return toon_format.decode(result.content[0].text)


@contextmanager
def _serve_asgi_app(app):
    import uvicorn

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    host, port = sock.getsockname()
    del host
    sock.close()

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("Failed to start ASGI test server.")
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def _real_fastmcp_or_skip():
    fastmcp = pytest.importorskip("fastmcp")
    try:
        importlib.import_module("fastmcp").FastMCP
        importlib.import_module("fastmcp").Client
    except AttributeError:
        pytest.skip("real fastmcp package with FastMCP and Client exports is not installed")
    return fastmcp


@pytest.mark.integration
def test_runtime_exposes_explicit_starlette_and_fastmcp_outputs() -> None:
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.starlette import StarletteAdapter

    class User(Stack(Model)):
        __tablename__ = "multi_users"

        @GET("")
        def list(self):
            return [{"name": "Ada"}]

        @GET("{id}")
        def get(self, id):
            return {"id": id}

        @POST("")
        def create(self, name):
            return {"name": name}

    class Order(Stack(Model)):
        __tablename__ = "multi_orders"

        @GET("")
        def list(self):
            return [{"name": "Order"}]

        @GET("{id}")
        def get(self, id):
            return {"id": id}

    runtime = Stackemic(
        "multi",
        stacks=[User, Order],
        database=testing_database_for([User, Order]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        plugins=[],
    )
    bind_mcp(runtime, include=("User.*",))

    assert set(runtime.outputs) == {"starlette", "fastmcp", "clients"}
    assert runtime.outputs["starlette"].kind == "asgi"
    assert runtime.outputs["fastmcp"].kind == "server"
    assert runtime.app is runtime.outputs["starlette"].target
    mcp_server = runtime.outputs["fastmcp"].target.servers["default"]
    tool_names = {tool.name for tool in asyncio.run(mcp_server.list_tools())}
    resource_paths = {
        str(template.uri_template) for template in asyncio.run(mcp_server.list_resource_templates())
    } | {str(uri) for uri in asyncio.run(mcp_server.list_resources())}
    assert tool_names
    assert all(name.startswith("user_") for name in tool_names)
    assert resource_paths == {
        "stackemic://multi_users/{id}",
        "stackemic://tool-results/{snapshot_id}{?path,page,page_size}",
    }
    assert all("order" not in name for name in tool_names)
    assert all("orders" not in path for path in resource_paths)
    assert callable(runtime.adapter_contexts["fastmcp"].executor.execute)


@pytest.mark.integration
def test_bound_module_builds_named_mcp_server_from_explicit_membership() -> None:
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class User(Stack(Model)):
        __tablename__ = "declared_mcp_users"

        @GET("")
        def list(self):
            return [{"name": "Ada"}]

    runtime = Stackemic(
        "declared-mcp",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[FastMCPAdapter()],
    )
    runtime.fastmcp.server("public", endpoints={"User.list": {}}, access="public")

    assert runtime.mcp.names() == ("public",)
    server = runtime.mcp.server("public")
    assert {tool.name for tool in asyncio.run(server.list_tools())} == {"user_list"}
    assert runtime.outputs["fastmcp"].metadata["servers"]["public"]["routes"]


@pytest.mark.integration
def test_bound_module_builds_named_mcp_server_with_default_transport_config() -> None:
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class User(Stack(Model)):
        __tablename__ = "implicit_mcp_users"

        @GET("")
        def list(self):
            return [{"name": "Ada"}]

    runtime = Stackemic(
        "implicit-mcp",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[FastMCPAdapter()],
    )
    runtime.fastmcp.server("client", endpoints={"User.list": {}}, access="public")

    assert runtime.mcp.names() == ("client",)
    assert {tool.name for tool in asyncio.run(runtime.mcp.server("client").list_tools())} == {
        "user_list"
    }


@pytest.mark.integration
def test_runtime_rejects_unknown_mcp_server_target() -> None:
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class User(Stack(Model)):
        __tablename__ = "unknown_mcp_target_users"

        @GET("")
        def list(self):
            return []

    runtime = Stackemic(
        "unknown-mcp-target",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[FastMCPAdapter()],
    )
    with pytest.raises(ValueError, match="Unknown mcp endpoint selector"):
        runtime.fastmcp.server("public", endpoints=["missing"], access="public")


@pytest.mark.integration
def test_runtime_without_fastmcp_adapter_has_no_fastmcp_registry() -> None:
    class User(Stack(Model)):
        __tablename__ = "missing_mcp_adapter_users"

        @GET("")
        def list(self):
            return []

    runtime = Stackemic(
        "missing-mcp-adapter",
        stacks=[User],
        database=testing_database_for([User]),
    )
    assert not hasattr(runtime, "fastmcp")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_runtime_mcp_facade_exposes_generated_client_and_in_process_client() -> None:
    _real_fastmcp_or_skip()
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class User(Stack(Model)):
        __tablename__ = "facade_users"

        @GET("")
        def list(self):
            return [{"name": "Ada"}]

        @GET("{id}")
        def get(self, id):
            return {"id": id}

        @POST("")
        def create(self, name):
            return {"name": name}

    runtime = Stackemic(
        "facade-app",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, server="client", include=("User.*",), access=False)

    assert runtime.mcp.names() == ("client",)
    assert runtime.mcp.server("client") is runtime.outputs["fastmcp"].target.servers["client"]

    async with runtime.mcp.client("client") as client:
        tools = {tool.name for tool in await client.list_tools()}
        assert tools == {"user_list", "user_create"}
        created = await client.call_tool("user_create", {"name": "Ada"})
        assert _decode_tool_result(created) == {"name": "Ada"}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_query_only_get_starts_and_dispatches_as_real_fastmcp_tool() -> None:
    _real_fastmcp_or_skip()
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class Runner(Stack(Model)):
        __tablename__ = "query_get_runners"

        @GET("status")
        def status(self, run_id: str) -> dict[str, object]:
            return {"run_id": run_id, "state": "running"}

    runtime = Stackemic(
        "query-get-fastmcp",
        stacks=[Runner],
        database=testing_database_for([Runner]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, server="runner", include=("Runner.status",), access=False)

    async with runtime.mcp.client("runner") as client:
        tools = {tool.name for tool in await client.list_tools()}
        assert tools == {"runner_status"}

        result = await client.call_tool("runner_status", {"run_id": "run-42"})

    assert _decode_tool_result(result) == {"run_id": "run-42", "state": "running"}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fastmcp_generated_clients_streamable_http_mounts_are_reachable() -> None:
    from stackemic.adapters.fastmcp import FastMCPAdapter

    fastmcp = _real_fastmcp_or_skip()

    class User(Stack(Model)):
        __tablename__ = "transport_mount_users"

        @GET("")
        def list(self):
            return [{"kind": "user"}]

        @GET("{id}")
        def get(self, id):
            return {"kind": "user", "id": id}

        @POST("")
        def create(self, name):
            return {"kind": "user", "name": name}

    class AdminJob(Stack(Model)):
        __tablename__ = "transport_mount_admin_jobs"

        @GET("")
        def list(self):
            return [{"kind": "admin"}]

        @GET("{id}")
        def get(self, id):
            return {"kind": "admin", "id": id}

        @POST("")
        def create(self, name):
            return {"kind": "admin", "name": name}

    runtime = Stackemic(
        "transport-mounts",
        stacks=[User, AdminJob],
        database=testing_database_for([User, AdminJob]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, server="client", include=("User.*",), access=False)
    bind_mcp(runtime, server="admin", include=("AdminJob.*",), access=False)

    assert runtime.mcp.names() == ("client", "admin")

    with _serve_asgi_app(runtime.app) as base_url:
        client_url = runtime.mcp.url("client", base_url=base_url)
        admin_url = runtime.mcp.url("admin", base_url=base_url)

        assert client_url.endswith("/mcp/client")
        assert admin_url.endswith("/mcp/admin")

        async with fastmcp.Client(client_url) as client:
            tools = {tool.name for tool in await client.list_tools()}
            assert tools == {"user_list", "user_create"}
            templates = {
                str(template.uri_template) for template in await client.list_resource_templates()
            }
            assert templates == {
                "stackemic://transport_mount_users/{id}",
                "stackemic://tool-results/{snapshot_id}{?path,page,page_size}",
            }

        async with fastmcp.Client(admin_url) as client:
            tools = {tool.name for tool in await client.list_tools()}
            assert tools == {"adminjob_list", "adminjob_create"}
            templates = {
                str(template.uri_template) for template in await client.list_resource_templates()
            }
            assert templates == {
                "stackemic://transport_mount_admin_jobs/{id}",
                "stackemic://tool-results/{snapshot_id}{?path,page,page_size}",
            }

        config = runtime.mcp.config(base_url=base_url)
        assert set(config["mcpServers"]) == {"transport-mounts-client", "transport-mounts-admin"}
        assert config["mcpServers"]["transport-mounts-client"]["url"] == client_url
        assert config["mcpServers"]["transport-mounts-admin"]["url"] == admin_url


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fastmcp_generated_clients_sse_mounts_are_reachable() -> None:
    fastmcp = _real_fastmcp_or_skip()
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class User(Stack(Model)):
        __tablename__ = "sse_mount_users"

        @GET("")
        def list(self):
            return [{"kind": "user"}]

        @GET("{id}")
        def get(self, id):
            return {"kind": "user", "id": id}

        @POST("")
        def create(self, name):
            return {"kind": "user", "name": name}

    class AdminJob(Stack(Model)):
        __tablename__ = "sse_mount_admin_jobs"

        @GET("")
        def list(self):
            return [{"kind": "admin"}]

        @GET("{id}")
        def get(self, id):
            return {"kind": "admin", "id": id}

        @POST("")
        def create(self, name):
            return {"kind": "admin", "name": name}

    runtime = Stackemic(
        "transport-mounts-sse",
        stacks=[User, AdminJob],
        database=testing_database_for([User, AdminJob]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, server="client", include=("User.*",), access=False, transports=("sse",))
    bind_mcp(runtime, server="admin", include=("AdminJob.*",), access=False, transports=("sse",))

    assert runtime.mcp.names() == ("client", "admin")

    with _serve_asgi_app(runtime.app) as base_url:
        client_url = runtime.mcp.url("client", transport="sse", base_url=base_url)
        admin_url = runtime.mcp.url("admin", transport="sse", base_url=base_url)

        assert client_url.endswith("/mcp/client/sse")
        assert admin_url.endswith("/mcp/admin/sse")

        async with fastmcp.Client(client_url) as client:
            tools = {tool.name for tool in await client.list_tools()}
            assert tools == {"user_list", "user_create"}
            templates = {
                str(template.uri_template) for template in await client.list_resource_templates()
            }
            assert templates == {
                "stackemic://sse_mount_users/{id}",
                "stackemic://tool-results/{snapshot_id}{?path,page,page_size}",
            }

        async with fastmcp.Client(admin_url) as client:
            tools = {tool.name for tool in await client.list_tools()}
            assert tools == {"adminjob_list", "adminjob_create"}
            templates = {
                str(template.uri_template) for template in await client.list_resource_templates()
            }
            assert templates == {
                "stackemic://sse_mount_admin_jobs/{id}",
                "stackemic://tool-results/{snapshot_id}{?path,page,page_size}",
            }

        config = runtime.mcp.config(base_url=base_url, transport="sse")
        assert set(config["mcpServers"]) == {
            "transport-mounts-sse-client",
            "transport-mounts-sse-admin",
        }
        assert config["mcpServers"]["transport-mounts-sse-client"]["url"].endswith(
            "/mcp/client/sse"
        )
        assert config["mcpServers"]["transport-mounts-sse-admin"]["url"].endswith("/mcp/admin/sse")


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["streamable-http", "sse"])
async def test_snapshot_resources_round_trip_over_http_transports(transport: str) -> None:
    fastmcp = _real_fastmcp_or_skip()
    from stackemic.adapters.fastmcp import FastMCPAdapter, MCPToolContentPolicy

    class Report(Stack(Model)):
        __tablename__ = f"snapshot_transport_{transport.replace('-', '_')}"

        @GET("export")
        def export(self) -> dict[str, object]:
            return {
                "status": "ready",
                "rows": [{"id": 1}, {"id": 2}],
            }

    runtime = Stackemic(
        f"snapshot-transport-{transport}",
        stacks=[Report],
        database=testing_database_for([Report]),
        adapters=[FastMCPAdapter()],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    runtime.fastmcp.server(
        "default",
        endpoints={"Report.export": {}},
        access="public",
        transports=(transport,),
        tool_content=MCPToolContentPolicy(decomposition="always", array_page_size=1),
    )

    with _serve_asgi_app(runtime.app) as base_url:
        url = runtime.mcp.url("default", transport=transport, base_url=base_url)
        async with fastmcp.Client(url, auth="shared-principal") as client:
            assert [tool.name for tool in await client.list_tools()] == ["report_export"]
            result = await client.call_tool("report_export", {})
            link = next(item for item in result.content if isinstance(item, ResourceLink))
            page = await client.read_resource(f"{link.uri}?path=%2Frows&page=2")

        async with fastmcp.Client(url, auth="shared-principal") as same_principal:
            shared_page = await same_principal.read_resource(f"{link.uri}?path=%2Frows")

        async with fastmcp.Client(url, auth="other-principal") as other_principal:
            with pytest.raises(MCPError) as denied:
                await other_principal.read_resource(f"{link.uri}?path=%2Frows")

    assert result.structured_content is not None
    assert result.structured_content["kind"] == "stackemic.tool_result_snapshot"
    assert result.structured_content["root"] == {
        "status": "ready",
        "rows": {"type": "array", "count": 2, "path": "/rows"},
    }
    assert result.structured_content["resource"] == {"uri": str(link.uri)}
    assert toon_format.decode(page[0].text)["value"] == [
        {
            "type": "object",
            "count": 1,
            "path": "/rows/1",
            "resource_uri": f"{link.uri}?path=%2Frows%2F1",
        }
    ]
    assert toon_format.decode(shared_page[0].text)["value"] == [
        {
            "type": "object",
            "count": 1,
            "path": "/rows/0",
            "resource_uri": f"{link.uri}?path=%2Frows%2F0",
        }
    ]
    assert denied.value.error.data["detail"]["code"] == ("mcp_tool_result_snapshot_invalid")


@pytest.mark.asyncio
async def test_anonymous_stateless_http_keeps_snapshot_candidate_inline() -> None:
    fastmcp = _real_fastmcp_or_skip()
    from stackemic.adapters.fastmcp import FastMCPAdapter, MCPToolContentPolicy

    class Report(Stack(Model)):
        __tablename__ = "snapshot_transport_stateless_http"

        @GET("export")
        def export(self) -> dict[str, object]:
            return {
                "status": "ready",
                "rows": [{"id": 1}, {"id": 2}],
            }

    expected = {
        "status": "ready",
        "rows": [{"id": 1}, {"id": 2}],
    }
    runtime = Stackemic(
        "snapshot-transport-stateless-http",
        stacks=[Report],
        database=testing_database_for([Report]),
        adapters=[FastMCPAdapter()],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    runtime.fastmcp.server(
        "default",
        endpoints={"Report.export": {}},
        access="public",
        transports=("streamable-http",),
        http_app_options={"stateless_http": True},
        tool_content=MCPToolContentPolicy(decomposition="always"),
    )

    with _serve_asgi_app(runtime.app) as base_url:
        url = runtime.mcp.url("default", transport="streamable-http", base_url=base_url)
        async with fastmcp.Client(url) as client:
            result = await client.call_tool("report_export", {})

    assert result.structured_content == expected
    assert toon_format.decode(result.content[0].text) == expected
    assert not any(isinstance(item, ResourceLink) for item in result.content)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fastmcp_capability_clients_share_endpoint_with_distinct_client_names() -> None:
    _real_fastmcp_or_skip()
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class Project(Stack(Model)):
        __tablename__ = "mcp_capability_projects"

        @GET("pulse")
        def pulse(self):
            return {
                "mcp_enabled": self.plugins.mcp.enabled,
                "client_name": self.plugins.mcp.client_name,
                "transport": self.plugins.mcp.transport,
            }

    runtime = Stackemic(
        "mcp-overlap",
        stacks=[Project],
        database=testing_database_for([Project]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, server="agent", include=("Project.pulse",), access=False)
    bind_mcp(runtime, server="operator", include=("Project.pulse",), access=False)

    assert runtime.mcp.names() == ("agent", "operator")

    async with runtime.mcp.client("agent") as agent_client:
        agent_result = await agent_client.call_tool("project_pulse", {})
        agent_data = _decode_tool_result(agent_result)
        assert agent_data["client_name"] == "agent"
        assert agent_data["mcp_enabled"] is True

    async with runtime.mcp.client("operator") as operator_client:
        operator_result = await operator_client.call_tool("project_pulse", {})
        operator_data = _decode_tool_result(operator_result)
        assert operator_data["client_name"] == "operator"
        assert operator_data["mcp_enabled"] is True


@pytest.mark.integration
def test_primary_lifespan_runs_once_and_secondary_output_skips_lifespan() -> None:
    from contextlib import asynccontextmanager

    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.plugins.sdk import PluginContribution
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    class _CountingLifespanPlugin:
        name = "counting_lifespan"

        def __init__(self):
            self.events: list[str] = []

        @asynccontextmanager
        async def _lifespan(self, _app):
            self.events.append("enter")
            try:
                yield
            finally:
                self.events.append("exit")

        def build(self, _ctx):
            return PluginContribution(lifespan=(self._lifespan,))

    class User(Stack(Model)):
        __tablename__ = "lifespan_users"

        @GET("")
        def list(self):
            return [{"name": "Ada"}]

    plugin = _CountingLifespanPlugin()

    runtime = Stackemic(
        "lifespan",
        stacks=[User],
        database=testing_database_for([User]),
        policy_defaults={"auth": {"enabled": False, "required": False}},
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        plugins=[plugin],
    )

    assert runtime.outputs["starlette"].context.lifespan is not None
    assert runtime.outputs["fastmcp"].context.lifespan is None
    assert plugin.events == []

    with TestClient(runtime.app) as client:
        response = client.get("/lifespan_users")
        assert response.status_code == 200
        assert plugin.events == ["enter"]

    assert plugin.events == ["enter", "exit"]


@pytest.mark.integration
def test_stackemic_test_client_owns_fastmcp_lifespan_in_one_task() -> None:
    _real_fastmcp_or_skip()
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.starlette import StarletteAdapter

    class User(Stack(Model)):
        __tablename__ = "test_client_fastmcp_users"

        @GET("")
        def list(self):
            return [{"name": "Ada"}]

    with StackemicTestClient(
        "test-client-fastmcp",
        stacks=[User],
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    ) as client:
        response = client.get("/test_client_fastmcp_users")
        assert response.status_code == 200
        assert response.json() == [{"name": "Ada"}]


def test_secondary_asgi_adapter_is_rejected() -> None:
    pytest.importorskip("stackemic.adapters.fastapi")
    from stackemic.adapters.fastapi import FastAPIAdapter

    class User(Stack(Model)):
        __tablename__ = "multi_users_rejected"

        @GET("")
        def list(self):
            return [{"name": "Ada"}]

    with pytest.raises(TypeError, match="Only one ASGI adapter is supported"):
        Stackemic(
            "multi-rejected",
            stacks=[User],
            database=testing_database_for([User]),
            adapters=["starlette", FastAPIAdapter()],
        )


@pytest.mark.integration
@pytest.mark.parametrize("primary_adapter_name", ("starlette", "fastapi"))
def test_primary_asgi_and_secondary_fastmcp_share_runtime_execution(
    primary_adapter_name: str,
) -> None:
    from stackemic.adapters.fastmcp import FastMCPAdapter

    if primary_adapter_name == "starlette":
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        primary_adapter = "starlette"
        expected_primary_adapter_name = "starlette"
    else:
        pytest.importorskip("stackemic.adapters.fastapi")
        from stackemic.adapters.fastapi import FastAPIAdapter
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        primary_adapter = FastAPIAdapter()
        expected_primary_adapter_name = "fastapi"

    table_name = f"dual_{primary_adapter_name}_users"

    class User(Stack(Model)):
        __tablename__ = table_name
        id: int

        @GET("")
        def list(self):
            return [{"source": "shared-runtime", "transport": "http"}]

        @GET("{id}")
        def get(self, id):
            return {"source": "shared-runtime", "id": id}

        @POST("")
        def create(self, name):
            return {"source": "shared-runtime", "name": name}

    runtime = Stackemic(
        f"{primary_adapter_name}-mcp-dual",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[primary_adapter, FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, include=("User.*",))

    assert runtime.outputs[expected_primary_adapter_name].kind == "asgi"
    assert runtime.outputs["fastmcp"].kind == "server"
    assert (
        runtime.outputs[expected_primary_adapter_name].adapter_name == expected_primary_adapter_name
    )
    assert runtime.outputs["fastmcp"].adapter_name == "fastmcp"
    assert runtime.app is runtime.outputs[expected_primary_adapter_name].target
    assert (
        runtime.adapter_contexts[expected_primary_adapter_name].executor
        is runtime.adapter_contexts["fastmcp"].executor
    )
    assert runtime.adapter_contexts[expected_primary_adapter_name].is_primary is True
    assert runtime.adapter_contexts["fastmcp"].is_primary is False

    with TestClient(runtime.app) as client:
        http_list = client.get(f"/{table_name}")
        assert http_list.status_code == 200
        assert http_list.json() == [{"source": "shared-runtime", "transport": "http"}]

        http_create = client.post(f"/{table_name}", json={"name": "Ada"})
        assert http_create.status_code in {200, 201}
        assert http_create.json() == {"source": "shared-runtime", "name": "Ada"}

        mcp_server = runtime.outputs["fastmcp"].target.servers["default"]
        create_tool = asyncio.run(mcp_server.get_tool("user_create")).fn
        get_resource = asyncio.run(
            mcp_server.get_resource_template(f"stackemic://{table_name}/{{id}}")
        ).fn

        assert _decode_tool_result(asyncio.run(create_tool(name="MCP"))) == {
            "source": "shared-runtime",
            "name": "MCP",
        }
        assert asyncio.run(get_resource(id="42")) == {
            "source": "shared-runtime",
            "id": 42,
        }


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("primary_adapter_name", ("starlette", "fastapi"))
async def test_primary_asgi_and_fastmcp_work_through_real_fastmcp_client(
    primary_adapter_name: str,
) -> None:
    fastmcp = _real_fastmcp_or_skip()
    from stackemic.adapters.fastmcp import FastMCPAdapter

    if primary_adapter_name == "starlette":
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        primary_adapter = "starlette"
        expected_primary_adapter_name = "starlette"
    else:
        pytest.importorskip("stackemic.adapters.fastapi")
        from stackemic.adapters.fastapi import FastAPIAdapter
        from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

        primary_adapter = FastAPIAdapter()
        expected_primary_adapter_name = "fastapi"

    table_name = f"real_client_{primary_adapter_name}_users"

    class User(Stack(Model)):
        __tablename__ = table_name
        id: int

        @GET("")
        def list(self):
            return [{"source": primary_adapter_name, "transport": "http"}]

        @GET("{id}")
        def get(self, id):
            return {"source": primary_adapter_name, "id": id}

        @POST("")
        def create(self, name):
            return {"source": primary_adapter_name, "name": name}

    runtime = Stackemic(
        f"real-client-{primary_adapter_name}-fastmcp",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[primary_adapter, FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, include=("User.*",))

    response = TestClient(runtime.app).get(f"/{table_name}")
    assert response.status_code == 200
    assert response.json() == [{"source": primary_adapter_name, "transport": "http"}]

    assert runtime.outputs[expected_primary_adapter_name].kind == "asgi"
    assert runtime.outputs["fastmcp"].kind == "server"

    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        tools = {tool.name for tool in await client.list_tools()}
        assert tools == {"user_list", "user_create"}

        created = await client.call_tool("user_create", {"name": "MCP"})
        assert _decode_tool_result(created) == {"source": primary_adapter_name, "name": "MCP"}

        templates = {
            str(template.uri_template) for template in await client.list_resource_templates()
        }
        assert templates == {
            f"stackemic://{table_name}/{{id}}",
            "stackemic://tool-results/{snapshot_id}{?path,page,page_size}",
        }

        contents = await client.read_resource(f"stackemic://{table_name}/42")
        assert len(contents) == 1
        assert json.loads(contents[0].text) == {
            "source": primary_adapter_name,
            "id": 42,
        }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_fastmcp_client_gets_prompt_from_explicit_typed_membership() -> None:
    fastmcp = _real_fastmcp_or_skip()
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class PromptSource(Stack(Model)):
        __tablename__ = "prompt_sources"

        @POST("", summary="Build prompt")
        def build(self, topic: str) -> str:
            return f"Explain {topic}"

    runtime = Stackemic(
        "real-client-fastmcp-prompt",
        stacks=[PromptSource],
        database=testing_database_for([PromptSource]),
        adapters=[FastMCPAdapter()],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    runtime.fastmcp.server(
        "default",
        endpoints={
            "PromptSource.build": {
                "name": "promptsource.build",
                "prompt": True,
            },
        },
        access="public",
    )

    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        prompts = {prompt.name for prompt in await client.list_prompts()}
        assert prompts == {"promptsource_build"}

        result = await client.get_prompt("promptsource_build", {"topic": "Stackemic MCP"})
        assert result.messages[0].content.text == "Explain Stackemic MCP"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stack_scoped_fastmcp_plugin_exposes_only_owned_stack_to_real_client() -> None:
    fastmcp = _real_fastmcp_or_skip()
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

    class User(Model):
        __tablename__ = "scoped_mcp_users"
        id: int
        name: str

        @GET("")
        def list(self):
            return [{"stack": "user"}]

        @GET("{id}")
        def get(self, id):
            return {"stack": "user", "id": id}

        @POST("")
        def create(self, name):
            return {"stack": "user", "name": name}

    class Order(Model):
        __tablename__ = "scoped_mcp_orders"
        id: int
        name: str

        @GET("")
        def list(self):
            return [{"stack": "order"}]

        @GET("{id}")
        def get(self, id):
            return {"stack": "order", "id": id}

        @POST("")
        def create(self, name):
            return {"stack": "order", "name": name}

    UserStack = Stack(User, plugins=[])
    runtime = Stackemic(
        "stack-scoped-real-client-fastmcp",
        stacks=[UserStack, Stack(Order)],
        database=testing_database_for([User, Order]),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, include=("User.*",))

    http_client = TestClient(runtime.app)
    assert http_client.get("/scoped_mcp_users").json() == [{"stack": "user"}]
    assert http_client.get("/scoped_mcp_orders").json() == [{"stack": "order"}]

    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        tools = {tool.name for tool in await client.list_tools()}
        assert tools == {"user_list", "user_create"}
        assert all("order" not in tool_name for tool_name in tools)

        templates = {
            str(template.uri_template) for template in await client.list_resource_templates()
        }
        assert templates == {
            "stackemic://scoped_mcp_users/{id}",
            "stackemic://tool-results/{snapshot_id}{?path,page,page_size}",
        }

        created = await client.call_tool("user_create", {"name": "Ada"})
        assert _decode_tool_result(created) == {"stack": "user", "name": "Ada"}

        contents = await client.read_resource("stackemic://scoped_mcp_users/42")
        assert json.loads(contents[0].text) == {"stack": "user", "id": 42}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_fastmcp_client_sees_typed_required_and_enum_tool_schema() -> None:
    fastmcp = _real_fastmcp_or_skip()
    pytest.importorskip("stackemic.adapters.starlette")
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class User(Model):
        __tablename__ = "real_client_schema_users"
        __enums__ = {"status": ["draft", {"published": {"label": "Published"}}]}
        id: int
        name: str
        status: str
        include_history: bool

        @POST("")
        def create(self, name, status, include_history: bool = False):
            return {
                "name": name,
                "status": status,
                "include_history": include_history,
            }

    runtime = Stackemic(
        "real-client-fastmcp-schema",
        stacks=[Stack(User)],
        database=testing_database_for([User]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, include=("User.*",))

    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        schema = tools["user_create"].input_schema

        assert schema["properties"]["name"]["type"] == "string"
        assert schema["properties"]["status"]["enum"] == ["draft", "published"]
        assert schema["properties"]["include_history"]["type"] == "boolean"
        assert set(schema["required"]) == {"name", "status"}
        assert "_fastmcp_context" not in schema["properties"]

        created = await client.call_tool(
            "user_create",
            {"name": "Ada", "status": "published"},
        )
        assert _decode_tool_result(created) == {
            "name": "Ada",
            "status": "published",
            "include_history": False,
        }


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_fastmcp_client_auth_required_fails_closed_without_request_metadata() -> None:
    fastmcp = _real_fastmcp_or_skip()
    pytest.importorskip("stackemic.adapters.starlette")
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.plugins.sdk import PluginContribution

    class Admin(Model):
        __tablename__ = "real_client_auth_admin"
        id: int
        name: str

        @POST("")
        def create(self, name):
            return {"name": name}

    class _AuthCapabilityPlugin:
        name = "auth_capability"

        def build(self, _ctx):
            return PluginContribution(provided_capabilities=("auth",))

    runtime = Stackemic(
        "real-client-fastmcp-auth-required",
        stacks=[Stack(Admin)],
        database=testing_database_for([Admin]),
        adapters=[FastMCPAdapter()],
        plugins=[_AuthCapabilityPlugin()],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, include=("Admin.*",), access=True)

    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        with pytest.raises(
            Exception, match="mcp_auth_context_missing|auth is required|FastMCP auth"
        ):
            await client.call_tool("admin_create", {"name": "NoAuthHeaders"})


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_fastmcp_tool_errors_preserve_stackemic_payload() -> None:
    fastmcp = _real_fastmcp_or_skip()
    pytest.importorskip("stackemic.adapters.starlette")
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class ConfigSurface(Stack(BaseModel)):
        @POST("validate")
        def validate_config(self, name):
            raise ValidationError(
                "Generated config contains a stale plugin shape.",
                code="config_validation_error",
                details={"field": "plugins.rules"},
            )

    runtime = Stackemic(
        "real-client-fastmcp-structured-tool-error",
        stacks=[ConfigSurface],
        database=testing_database_for([ConfigSurface]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, include=("ConfigSurface.*",), access=False)

    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        result = await client.call_tool_mcp("configsurface_validate_config", {"name": "rules"})

    assert result.is_error is True
    assert result.structured_content["detail"]["code"] == "config_validation_error"
    assert (
        result.structured_content["detail"]["message"]
        == "Generated config contains a stale plugin shape."
    )
    assert result.structured_content["detail"]["method"] == "validate_config"
    assert result.meta["stackemic"]["status"] == 422
    assert "config_validation_error" in result.content[0].text


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_fastmcp_resource_errors_preserve_stackemic_payload() -> None:
    fastmcp = _real_fastmcp_or_skip()
    pytest.importorskip("stackemic.adapters.starlette")
    from stackemic.adapters.fastmcp import FastMCPAdapter

    class ConfigSurface(Stack(BaseModel)):
        @GET("configs/{id}")
        def read_config_record(self, id):
            raise ValidationError(
                "Generated config contains a stale plugin shape.",
                code="config_validation_error",
                details={"field": "plugins.rules", "id": id},
            )

    runtime = Stackemic(
        "real-client-fastmcp-structured-resource-error",
        stacks=[ConfigSurface],
        database=testing_database_for([ConfigSurface]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        policy_defaults={"auth": {"enabled": False, "required": False}},
    )
    bind_mcp(runtime, include=("ConfigSurface.*",), access=False)

    async with fastmcp.Client(runtime.outputs["fastmcp"].target.servers["default"]) as client:
        with pytest.raises(MCPError) as excinfo:
            await client.read_resource_mcp("stackemic://configsurface/configs/rules")

    assert excinfo.value.error.data["status"] == 422
    assert excinfo.value.error.data["payload"]["detail"]["code"] == "config_validation_error"
    assert (
        excinfo.value.error.data["payload"]["detail"]["message"]
        == "Generated config contains a stale plugin shape."
    )
    assert excinfo.value.error.data["payload"]["detail"]["method"] == "read_config_record"
