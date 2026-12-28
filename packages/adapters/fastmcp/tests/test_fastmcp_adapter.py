from __future__ import annotations

from types import SimpleNamespace

import pytest
import stackemic.adapters.fastmcp.runtime.servers as server_module
from stackemic.adapters.fastmcp import FastMCPAdapter, MCPToolContentPolicy
from stackemic.adapters.fastmcp.projection import map_endpoint_definition
from stackemic.adapters.fastmcp.specs import FastMCPServerSpec
from stackemic.adapters.sdk import AdapterDocumentationContext, ResolvedEndpointDefinition
from stackemic.adapters.sdk.testing import conformance_context
from stackemic.core.execution.policies.engine import PolicyEngine


def _route_spec(**overrides):
    base = {
        "id": "route-1",
        "owner": "User",
        "method_name": "List",
        "http_method": "GET",
        "path": "/users/{id}",
        "doc": {},
        "options": SimpleNamespace(stream=False),
        "type_info": SimpleNamespace(parameters={"id": str}),
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _policy_bindings(defaults=None):
    return SimpleNamespace(
        policy_engine=PolicyEngine(default_policies=defaults),
    )


def _server_extension(**options):
    return (SimpleNamespace(**options),)


def _mapped(route, ctx, definition=None):
    resolved = ResolvedEndpointDefinition(route=route, definition=definition or {})
    return map_endpoint_definition(resolved, ctx, server="default")[0]


def test_fastmcp_adapter_is_capability_only() -> None:
    adapter = FastMCPAdapter()
    assert not hasattr(adapter, "config")
    for kwargs in (
        {"transports": ("stdio",)},
        {"servers": {}},
        {"mount": "/mcp"},
        {"tool_content": MCPToolContentPolicy()},
        {"default_server_name": "old"},
    ):
        with pytest.raises(TypeError):
            FastMCPAdapter(**kwargs)


def test_fastmcp_adapter_builds_empty_bootstrap() -> None:
    ctx = SimpleNamespace(
        app_name="demo",
        routes=(_route_spec(),),
        bindings=_policy_bindings(),
        executor=SimpleNamespace(),
    )
    result = FastMCPAdapter().build(ctx)
    assert result.target.servers == {}
    assert result.mounts == ()
    assert result.runtime_mounts == ()
    assert result.projection.routes == ()


def test_fastmcp_server_transport_validation_before_publication() -> None:
    from stackemic import GET, BaseModel, Stack, Stackemic
    from stackemic.tooling.testing.helpers import testing_database_for

    class User(Stack(BaseModel)):
        __tablename__ = "fastmcp_adapter_server_options"

        @GET("", auth=False)
        def list(self) -> dict[str, bool]:
            return {"ok": True}

    app = Stackemic(
        "mcp-options",
        stacks=[User],
        database=testing_database_for([User]),
        adapters=[FastMCPAdapter()],
    )
    for kwargs in (
        {"mount": "relative"},
        {"port": True},
        {"transports": ()},
        {"transports": ("stdio", "stdio")},
        {"http_options": {"not_native": True}},
        {"stdio_options": {"not_native": True}},
        {"http_app_options": {"transport": "sse"}},
        {"tool_content": "invalid"},
    ):
        with pytest.raises((TypeError, ValueError)):
            app.fastmcp.server("invalid", **kwargs)
        assert "invalid" not in app.fastmcp.names()
    assert app.outputs["fastmcp"].metadata == {"servers": {}}


@pytest.mark.asyncio
async def test_real_fastmcp_server_registers_only_the_authored_tool_name() -> None:
    route = _route_spec(
        owner="MemoryIngestion",
        method_name="write_facts",
        http_method="POST",
        path="/memory/write-facts",
        type_info=SimpleNamespace(parameters={}),
    )
    ctx = SimpleNamespace(app_name="notebook", routes=(route,), executor=SimpleNamespace())
    server_spec = FastMCPServerSpec(server="default")
    mapping = _mapped(route, ctx, {"name": "memory.write_facts"})

    server = server_module.build_one_fastmcp_server(ctx, server_spec, (mapping,)).server

    assert await server.get_tool("memory_write_facts") is not None
    assert await server.get_tool("memoryingestion_write_facts") is None


@pytest.mark.asyncio
async def test_real_fastmcp_server_registers_generated_query_get_as_tool() -> None:
    async def status(self, run_id: str) -> dict[str, object]:
        del self
        return {"run_id": run_id}

    route = _route_spec(
        owner="Runner",
        method_name="status",
        http_method="GET",
        path="/runs/status",
        handler=status,
        type_info=SimpleNamespace(parameters={"run_id": str}, return_type=dict[str, object]),
    )
    ctx = SimpleNamespace(
        app_name="runner",
        routes=(route,),
        executor=SimpleNamespace(),
        config=SimpleNamespace(models={}),
        vectors=(),
    )
    server_spec = FastMCPServerSpec(server="runner")
    mapping = _mapped(route, ctx)

    server = server_module.build_one_fastmcp_server(ctx, server_spec, (mapping,)).server

    assert mapping.kind == "tool"
    assert await server.get_tool("runner_status") is not None


def test_fastmcp_adapter_builds_transport_mounts_and_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = SimpleNamespace(
        app_name="demo",
        routes=(
            _route_spec(),
            _route_spec(
                id="route-2",
                method_name="Create",
                http_method="POST",
                path="/users",
                options=SimpleNamespace(stream=False),
            ),
        ),
        bindings=_policy_bindings(),
        executor=SimpleNamespace(),
        adapter_extensions={"fastmcp": _server_extension(include=("User.*",))},
    )

    result = FastMCPAdapter().build(ctx)

    assert result.mounts == ()
    assert result.runtime_mounts == ()
    assert result.metadata == {"servers": {}}
    del monkeypatch


def test_fastmcp_adapter_documents_unconfigured_native_surfaces() -> None:
    route = _route_spec()
    ctx = conformance_context(
        (route,),
        executor=object(),
        adapter_name="fastmcp",
        output_name="fastmcp",
        is_primary=False,
        backend_name="fastmcp",
    )

    result = FastMCPAdapter().build(ctx)
    context = AdapterDocumentationContext(
        artifacts={},
        openapi={},
        route_endpoint_ids={route.id: route.id},
        runtime_origin=None,
        plugin_applications={},
    )
    document = result.documentation.project(context).document
    assert document["status"] == "unconfigured"
    assert document["surfaces"] == []
    assert document["entities"] == []
