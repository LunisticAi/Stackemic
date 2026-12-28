from __future__ import annotations

from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace

import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from mcp.shared.exceptions import MCPError
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.errors import PermissionDeniedError
from stackemic.tooling.testing.helpers import testing_database_for


class AccessProbe(Stack(BaseModel)):
    __tablename__ = "mcp_access_inheritance_probe"

    @GET("protected", auth=True)
    def protected(self) -> dict[str, str]:
        return {"access": "protected"}

    @GET("public", auth=False)
    def public(self) -> dict[str, str]:
        return {"access": "public"}

    @GET("default")
    def default(self) -> dict[str, str]:
        return {"access": "default"}

    @GET("items/{item_id}", auth=True)
    def item(self, item_id: str) -> dict[str, str]:
        return {"item_id": item_id}

    @GET("message", auth=True)
    def message(self) -> str:
        return "Protected prompt"

    @GET("admin", auth={"enabled": True, "required": False, "permissions": ["admin"]})
    def admin(self) -> dict[str, bool]:
        return {"admin": True}


def _app(*, default_required: bool = True, granted: tuple[str, ...] = ()) -> Stackemic:
    def authenticate(_route, request, _config):
        if request.headers.get("authorization") != "Bearer inheritance-test-token":
            raise PermissionDeniedError("Authentication required")
        request.state.user = SimpleNamespace(id="mcp-reader", granted=granted)

    return Stackemic(
        "mcp-access-inheritance",
        stacks=[AccessProbe],
        database=testing_database_for([AccessProbe]),
        adapters=[FastMCPAdapter()],
        plugins=[],
        auth_policy=authenticate,
        policy_defaults={"auth": {"enabled": default_required, "required": default_required}},
    )


def _mappings(app: Stackemic):
    return {
        (component.mapping.route_spec.method_name, component.mapping.kind): component.mapping
        for component in app.outputs["fastmcp"].target.managed_components["mixed"]
        if component.mapping is not None
    }


@asynccontextmanager
async def _http_client(server, token):
    http_app = server.http_app(path="/mcp", stateless_http=True)

    def http_client_factory(**kwargs):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=http_app), **kwargs)

    transport = StreamableHttpTransport(
        "http://testserver/mcp", auth=token, httpx_client_factory=http_client_factory
    )
    async with http_app.router.lifespan_context(http_app), Client(transport) as client:
        yield client


@pytest.mark.asyncio
@pytest.mark.parametrize("server_options", [{}, {"access": "inherit"}], ids=["omitted", "inherit"])
@pytest.mark.parametrize("installed_auth", ["application-context", "runtime-capability"])
async def test_inherited_server_preserves_mixed_route_authentication(
    server_options, installed_auth
) -> None:
    app = _app()
    policies = {route.id: deepcopy(route.options.policies) for route in app.config.routes}
    server = app.fastmcp.server(
        "mixed",
        endpoints=["AccessProbe.protected", "AccessProbe.public"],
        installed_auth=installed_auth,
        **server_options,
    )

    async with Client(server) as client:
        denied = await client.call_tool("accessprobe_protected", {}, raise_on_error=False)
        assert denied.is_error
        assert "mcp_auth_context_missing" in denied.content[0].text
        assert (await client.call_tool("accessprobe_public", {})).data == {"access": "public"}

    mappings = _mappings(app)
    assert mappings[("protected", "tool")].auth == "required"
    assert mappings[("public", "tool")].auth == "public"
    assert all(mapping.policy_overrides == {} for mapping in mappings.values())
    bundle = app.outputs["fastmcp"].target
    assert bundle.generated_clients["mixed"].auth == "inherit"
    assert bundle.generated_clients["mixed"].installed_auth == installed_auth
    assert bundle.metadata["servers"]["mixed"]["auth"] == "inherit"
    assert len(bundle.runtime_mounts) == 1
    assert bundle.runtime_mounts[0].server == "mixed"
    assert all(mount.installed_auth == installed_auth for mount in bundle.runtime_mounts)
    assert {route.id: route.options.policies for route in app.config.routes} == policies


@pytest.mark.asyncio
@pytest.mark.parametrize("default_required", [False, True])
async def test_inherited_server_uses_application_auth_defaults(default_required) -> None:
    app = _app(default_required=default_required)
    server = app.fastmcp.server("mixed", endpoints=["AccessProbe.default"])
    async with Client(server) as client:
        result = await client.call_tool("accessprobe_default", {}, raise_on_error=False)
        assert result.is_error is default_required
    assert _mappings(app)[("default", "tool")].policy_overrides == {}
    assert app.outputs["fastmcp"].target.generated_clients["mixed"].installed_auth == (
        "application-context" if default_required else "public"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("layer", ["endpoint", "role"])
@pytest.mark.parametrize("access", ["required", "public"])
async def test_inherited_server_honors_endpoint_and_role_access(layer, access) -> None:
    app = _app()
    method = "public" if access == "required" else "protected"
    fields = {"access": access}
    server = app.fastmcp.server(
        "mixed",
        endpoints={
            f"AccessProbe.{method}": fields
            if layer == "endpoint"
            else {"tool": fields, "prompt": True}
        },
    )
    async with Client(server) as client:
        result = await client.call_tool(f"accessprobe_{method}", {}, raise_on_error=False)
        assert result.is_error is (access == "required")
    mapping = _mappings(app)[(method, "tool")]
    assert mapping.auth == access
    assert mapping.policy_overrides == {
        "auth": {"enabled": access == "required", "required": access == "required"}
    }
    if layer == "role":
        prompt = _mappings(app)[(method, "prompt")]
        assert prompt.auth == ("public" if method == "public" else "required")
        assert prompt.policy_overrides == {}
    # A role override leaves the other role's source policy intact.
    assert app.outputs["fastmcp"].target.generated_clients["mixed"].installed_auth == (
        "application-context" if access == "required" or layer == "role" else "public"
    )


@pytest.mark.asyncio
async def test_role_access_overrides_common_access() -> None:
    app = _app()
    server = app.fastmcp.server(
        "mixed",
        endpoints={
            "AccessProbe.protected": {
                "access": "required",
                "tool": {"access": "public"},
                "prompt": True,
            }
        },
    )
    async with Client(server) as client:
        result = await client.call_tool("accessprobe_protected", {}, raise_on_error=False)
        assert result.data == {"access": "protected"}
    mappings = _mappings(app)
    assert mappings[("protected", "tool")].auth == "public"
    assert mappings[("protected", "prompt")].auth == "required"


@pytest.mark.asyncio
@pytest.mark.parametrize("access", ["required", "public"])
async def test_required_wins_over_public_between_server_and_endpoint(access) -> None:
    app = _app()
    opposite = "public" if access == "required" else "required"
    server = app.fastmcp.server(
        "mixed",
        endpoints={
            "AccessProbe.public": {"access": opposite},
            "AccessProbe.protected": {"tool": {"access": opposite}, "prompt": True},
        },
        access=access,
    )
    async with Client(server) as client:
        for method in ("public", "protected"):
            result = await client.call_tool(f"accessprobe_{method}", {}, raise_on_error=False)
            assert result.is_error
    mappings = _mappings(app)
    assert mappings[("public", "tool")].auth == "required"
    assert mappings[("protected", "tool")].auth == "required"
    assert mappings[("protected", "prompt")].auth == access


@pytest.mark.asyncio
@pytest.mark.parametrize("token", [None, "wrong-token", "inheritance-test-token"])
@pytest.mark.parametrize("role", ["tool", "default", "prompt", "resource", "resource_template"])
async def test_inherited_server_authenticates_streamable_http_calls(token, role) -> None:
    app = _app()
    server = app.fastmcp.server(
        "mixed",
        endpoints={
            "AccessProbe.protected": {
                "tool": True,
                "resource": "access://protected",
            },
            "AccessProbe.message": {"prompt": True},
            "AccessProbe.item": {"resource": "access://items/{item_id}"},
            "AccessProbe.public": {},
            "AccessProbe.default": {},
        },
    )
    async with _http_client(server, token) as client:
        if role in {"tool", "default"}:
            method = "protected" if role == "tool" else "default"
            result = await client.call_tool(f"accessprobe_{method}", {}, raise_on_error=False)
            assert result.is_error is (token != "inheritance-test-token")
            if token == "inheritance-test-token":
                assert result.data == {"access": method}
        else:

            async def invoke():
                if role == "prompt":
                    return await client.get_prompt("accessprobe_message", {})
                uri = "access://protected" if role == "resource" else "access://items/123"
                return await client.read_resource(uri)

            if token == "inheritance-test-token":
                assert await invoke()
            else:
                with pytest.raises(MCPError, match="403"):
                    await invoke()
        assert (await client.call_tool("accessprobe_public", {})).data == {"access": "public"}


@pytest.mark.asyncio
@pytest.mark.parametrize("granted", [(), ("reader",), ("admin",)])
async def test_inherited_server_preserves_permission_authorization(granted) -> None:
    app = _app(granted=granted)
    server = app.fastmcp.server("mixed", endpoints=["AccessProbe.admin"])
    mapping = _mappings(app)[("admin", "tool")]
    assert mapping.policy_overrides == {}
    assert mapping.route_spec.options.policies["auth"]["permissions"] == ["admin"]
    assert app.outputs["fastmcp"].target.generated_clients["mixed"].installed_auth == (
        "application-context"
    )
    async with _http_client(server, "inheritance-test-token") as client:
        result = await client.call_tool("accessprobe_admin", {}, raise_on_error=False)
        assert result.is_error is ("admin" not in granted)
        if "admin" in granted:
            assert result.data == {"admin": True}
        else:
            assert "Missing required permission" in result.content[0].text


@pytest.mark.parametrize("access", [None, False, True, 0, "", "invalid"])
def test_server_rejects_invalid_access_even_without_routes(access) -> None:
    app = _app()
    with pytest.raises((TypeError, ValueError), match="builder access must be"):
        app.fastmcp.server("mixed", endpoints=[], access=access)
    assert app.fastmcp.names() == ()
