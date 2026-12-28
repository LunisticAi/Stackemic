from __future__ import annotations

import logging

import pytest
from stackemic import GET, BaseModel, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.fastmcp.documentation import create_documentation
from stackemic.adapters.fastmcp.runtime.state import MCPSessionState
from stackemic.adapters.sdk import AdapterDocumentationContext, validate_adapter_documentation
from stackemic.tooling.testing.helpers import testing_database_for


class ScopeCatalog(Stack(BaseModel)):
    __tablename__ = "session_scope_catalog"

    @GET("", auth=False)
    def list(self) -> dict[str, bool]:
        return {"ok": True}


def _app() -> Stackemic:
    return Stackemic(
        "session-scope",
        stacks=[ScopeCatalog],
        database=testing_database_for([ScopeCatalog]),
        adapters=[FastMCPAdapter()],
    )


def _document(app: Stackemic) -> dict:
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
    return validate_adapter_documentation(
        contribution.project(context).document,
        output_name="fastmcp",
        adapter_name="fastmcp",
        route_endpoint_ids=context.route_endpoint_ids,
        plugin_ids=(),
    )


def _session_requirement(document: dict, server: str) -> dict:
    surface = next(item for item in document["surfaces"] if item["name"] == server)
    return next(item for item in surface["requirements"] if item["title"] == "Session state scope")


def test_documentation_states_the_session_scope_of_each_transport() -> None:
    app = _app()
    app.fastmcp.server(
        "public",
        endpoints={"ScopeCatalog.list": {}},
        access="public",
        transports=("in-process", "streamable-http"),
    )
    app.fastmcp.server(
        "private",
        endpoints={"ScopeCatalog.list": {}},
        access="required",
        transports=("sse", "stdio"),
    )

    document = _document(app)
    public = _session_requirement(document, "public")
    private = _session_requirement(document, "private")

    assert public["kind"] == "capability"
    assert public["required"] is False
    assert public["evidence"] == "in-process=process, streamable-http=header"
    assert private["evidence"] == "sse=credential, stdio=process"
    assert "one token per client" in private["remediation"]
    assert "mcp-session-id" in public["remediation"]


def test_client_protocol_option_selects_the_connect_mode() -> None:
    app = _app()
    app.fastmcp.server("default", endpoints={"ScopeCatalog.list": {}}, access="public")

    assert app.mcp.client("default", protocol="legacy").mode == "legacy"
    assert app.mcp.client("default", protocol="modern").mode == "2026-07-28"
    assert app.mcp.client("default").mode == "auto"
    with pytest.raises(ValueError, match="protocol must be 'modern' or 'legacy'"):
        app.mcp.client("default", protocol="2024")
    with pytest.raises(TypeError, match="either protocol or mode"):
        app.mcp.client("default", protocol="legacy", mode="legacy")


@pytest.mark.asyncio
async def test_unavailable_state_names_the_reason_and_warns_once(caplog) -> None:
    reason = "MCP session state is not available: test reason. Do the test fix."
    first = MCPSessionState.disabled(scope="none", reason=reason)
    second = MCPSessionState.disabled(scope="none", reason=reason)

    assert first.scope == "none"
    with caplog.at_level(logging.WARNING):
        with pytest.raises(RuntimeError, match="test reason. Do the test fix."):
            await first.get("cursor")
        with pytest.raises(RuntimeError, match="test reason"):
            await second.set("cursor", 1)

    assert [record.getMessage() for record in caplog.records].count(reason) == 1


@pytest.mark.asyncio
async def test_state_outside_an_mcp_request_keeps_the_generic_message() -> None:
    state = MCPSessionState.disabled()

    assert state.scope == "none"
    with pytest.raises(RuntimeError, match="outside an active FastMCP session"):
        await state.get("cursor")
