from __future__ import annotations

import asyncio
import inspect
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastmcp import FastMCP
from fastmcp.tools import ToolResult
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult
from stackemic.adapters.fastmcp.projection import map_endpoint_definition
from stackemic.adapters.fastmcp.request import resolve_mcp_workspace_path
from stackemic.adapters.fastmcp.request.context import (
    MCPWorkspacesManager,
    build_mcp_ctx,
)
from stackemic.adapters.fastmcp.runtime.resources import build_resource, build_resource_template
from stackemic.adapters.fastmcp.runtime.servers import build_prompt
from stackemic.adapters.fastmcp.runtime.tools import build_tool
from stackemic.adapters.sdk import ExecutionStreamError, ResolvedEndpointDefinition
from stackemic.errors import PermissionDeniedError, StackemicError
from stackemic.runtime.serve.execution.response import ExecutionResult, ExecutionStream

from packages.adapters.fastmcp.tests._registration import (
    register_resource_template as register_template,
)


class _Executor:
    def __init__(self, result: ExecutionResult | ExecutionStream) -> None:
        self.result = result
        self.requests: list[object] = []

    async def execute(self, request: object) -> ExecutionResult | ExecutionStream:
        self.requests.append(request)
        return self.result


def _route(**overrides: object) -> SimpleNamespace:
    values = {
        "id": "route-1",
        "owner": "User",
        "method_name": "Create",
        "http_method": "POST",
        "path": "/users/{id}",
        "doc": {},
        "options": SimpleNamespace(stream=False),
        "type_info": SimpleNamespace(parameters={"id": str, "include": str}),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _mapping(route: SimpleNamespace, definition: dict | None = None):
    resolved = ResolvedEndpointDefinition(route=route, definition=definition or {})
    return map_endpoint_definition(resolved, SimpleNamespace(routes=(route,)), server="default")[0]


def _built_tool(ctx, mapping):
    """Build one managed tool and return its callable."""
    return build_tool(ctx, mapping).fn


def _built_resource(ctx, mapping):
    if mapping.kind == "resource_template":
        component = build_resource_template(ctx, mapping)
    else:
        component = build_resource(ctx, mapping)
    return component.fn


@pytest.mark.asyncio
async def test_tool_invocation_builds_fresh_request_scoped_context(tmp_path: Path) -> None:
    route = _route()
    executor = _Executor(ExecutionResult(status=200, data={"ok": True}))
    ctx = SimpleNamespace(executor=executor, config=SimpleNamespace(models={}))
    tool = _built_tool(ctx, _mapping(route))

    request_context = SimpleNamespace(
        headers={"authorization": "Bearer token"},
        roots=[tmp_path.as_uri()],
        session_id="transport-session",
        request_id="request-1",
        client_id="client-1",
        client=None,
        get_state=lambda key: None,
        set_state=lambda key, value: None,
        delete_state=lambda key: None,
    )
    result = await tool(id="123", include="posts", _request_context=request_context)

    assert isinstance(result, ToolResult)
    assert result.content[0].text == "ok: true"
    assert result.structured_content == {"ok": True}
    request = executor.requests[0]
    assert request.path_params == {"id": "123"}
    assert request.query_params == {"include": "posts"}
    assert request.headers == {"authorization": "Bearer token"}
    assert request.plugins["mcp"].session.id == "transport-session"
    assert request.plugins["mcp"].session.request_id == "request-1"
    assert request.plugins["mcp"].session.workspace_path == str(tmp_path.resolve())
    assert request.state["workspace_id"] == str(tmp_path.resolve())
    assert request.transport_request.state.workspace_id == str(tmp_path.resolve())
    assert request.plugins["mcp"].session.state.enabled is True
    assert request.plugins["mcp"].session.state.session_id == "transport-session"
    assert "sessions" not in request.plugins["mcp"]


@pytest.mark.asyncio
async def test_each_tool_call_gets_independent_request_state() -> None:
    route = _route(path="/users/{id}", type_info=SimpleNamespace(parameters={"id": str}))
    executor = _Executor(ExecutionResult(status=200, data={"ok": True}))
    ctx = SimpleNamespace(executor=executor, config=SimpleNamespace(models={}))
    tool = _built_tool(ctx, _mapping(route))

    await tool(
        id="1",
        _request_context=SimpleNamespace(state={"value": 1}, headers={}, client=None),
    )
    await tool(
        id="2",
        _request_context=SimpleNamespace(state={"value": 2}, headers={}, client=None),
    )

    assert executor.requests[0] is not executor.requests[1]
    assert executor.requests[0].state == {"value": 1}
    assert executor.requests[1].state == {"value": 2}


@pytest.mark.asyncio
async def test_resource_invocation_uses_explicit_uri_without_request_url() -> None:
    from fastmcp import Client

    route = _route(type_info=SimpleNamespace(parameters={"id": str}))
    executor = _Executor(ExecutionResult(status=200, data={"ok": True}))
    ctx = SimpleNamespace(executor=executor, config=SimpleNamespace(models={}))
    server = FastMCP("fixture")
    mapping = _mapping(
        route,
        {"resource": "users://{id}"},
    )
    register_template(server, ctx, mapping)

    async with Client(server) as client:
        await client.read_resource("users://123")

    assert str(executor.requests[0].transport_request.url) == "users://{id}"


@pytest.mark.asyncio
async def test_concurrent_mcp_workspaces_do_not_bleed(tmp_path: Path) -> None:
    route = _route(
        path="/users/{id}",
        type_info=SimpleNamespace(parameters={"id": str}),
    )
    executor = _Executor(ExecutionResult(status=200, data={"ok": True}))
    ctx = SimpleNamespace(executor=executor, config=SimpleNamespace(models={}))
    tool = _built_tool(ctx, _mapping(route))
    workspaces = (tmp_path / "one", tmp_path / "two")
    for workspace in workspaces:
        workspace.mkdir()

    await asyncio.gather(
        tool(
            id="one",
            _request_context=SimpleNamespace(
                roots=[workspaces[0].as_uri()],
                headers={},
                client=None,
            ),
        ),
        tool(
            id="two",
            _request_context=SimpleNamespace(
                roots=[workspaces[1].as_uri()],
                headers={},
                client=None,
            ),
        ),
    )

    by_id = {
        request.path_params["id"]: request.plugins["mcp"].session.workspace_path
        for request in executor.requests
    }
    assert by_id == {
        "one": str(workspaces[0].resolve()),
        "two": str(workspaces[1].resolve()),
    }


@pytest.mark.asyncio
async def test_resource_and_prompt_dispatch_through_same_executor() -> None:
    route = _route()
    executor = _Executor(ExecutionResult(status=200, data={"ok": True}))
    ctx = SimpleNamespace(executor=executor, config=SimpleNamespace(models={}))
    mappings = map_endpoint_definition(
        ResolvedEndpointDefinition(
            route=route,
            definition={"resource": "users://{id}/{include}", "prompt": True},
        ),
        SimpleNamespace(routes=(route,)),
        server="default",
    )
    resource = _built_resource(ctx, mappings[0])
    prompt = build_prompt(ctx, mappings[1]).fn
    assert await resource(id="1", include="all") == {"ok": True}
    assert await prompt(id="2", include="none") == {"ok": True}
    assert len(executor.requests) == 2


@pytest.mark.asyncio
async def test_successful_stream_returns_structured_result_wrapper() -> None:
    async def chunks():
        yield {"id": "one"}
        yield {"id": "two"}

    route = _route(options=SimpleNamespace(stream=True))
    executor = _Executor(ExecutionStream(status=200, chunks=chunks()))
    ctx = SimpleNamespace(executor=executor, config=SimpleNamespace(models={}))
    tool = _built_tool(ctx, _mapping(route))

    result = await tool(id="1", include="all")

    assert isinstance(result, ToolResult)
    assert result.structured_content == {
        "result": [
            {"id": "one"},
            {"id": "two"},
        ]
    }


@pytest.mark.asyncio
async def test_stream_error_frame_is_a_tool_failure_not_successful_data() -> None:
    async def chunks():
        yield {"partial": True}
        raise ExecutionStreamError(
            PermissionDeniedError("Authentication required"),
            {
                "detail": {
                    "code": "permission_denied",
                    "message": "Authentication required",
                    "status": 403,
                }
            },
        )

    route = _route(options=SimpleNamespace(stream=True))
    executor = _Executor(ExecutionStream(status=200, chunks=chunks()))
    ctx = SimpleNamespace(executor=executor, config=SimpleNamespace(models={}))
    tool = _built_tool(ctx, _mapping(route))

    result = await tool(id="1", include="all")

    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    assert result.structured_content == {
        "detail": {
            "code": "permission_denied",
            "message": "Authentication required",
            "status": 403,
        }
    }
    assert result.meta["stackemic"]["status"] == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("surface", ["resource_template", "prompt"])
async def test_stream_error_frame_raises_mcp_error_for_non_tool_surfaces(
    surface: str,
) -> None:
    async def chunks():
        raise ExecutionStreamError(
            StackemicError("invalid", status=422, code="request_validation_failed"),
            {
                "detail": {
                    "code": "request_validation_failed",
                    "message": "invalid",
                    "status": 422,
                }
            },
        )
        yield

    # Non-tool surfaces reject streaming routes at mapping time, but the
    # executor's stream result with its error frame is what this test pins.
    route = _route(options=SimpleNamespace(stream=False))
    executor = _Executor(ExecutionStream(status=200, chunks=chunks()))
    ctx = SimpleNamespace(executor=executor, config=SimpleNamespace(models={}))
    roles = map_endpoint_definition(
        ResolvedEndpointDefinition(
            route=route,
            definition={"resource": "users://{id}/{include}", "prompt": True},
        ),
        SimpleNamespace(routes=(route,)),
        server="default",
    )
    role_mapping = next(item for item in roles if item.kind == surface)
    if surface == "resource_template":
        invoke = _built_resource(ctx, role_mapping)
    else:
        invoke = build_prompt(ctx, role_mapping).fn

    with pytest.raises(MCPError) as exc_info:
        await invoke(id="1", include="all")

    assert exc_info.value.error.data["status"] == 422
    assert exc_info.value.error.data["payload"]["detail"]["code"] == ("request_validation_failed")


@pytest.mark.asyncio
async def test_cancelled_mcp_stream_closes_upstream_generator_immediately() -> None:
    started = asyncio.Event()
    finalized = asyncio.Event()

    async def chunks():
        try:
            started.set()
            yield {"partial": True}
            await asyncio.Event().wait()
        finally:
            finalized.set()

    route = _route(options=SimpleNamespace(stream=True))
    executor = _Executor(ExecutionStream(status=200, chunks=chunks()))
    ctx = SimpleNamespace(executor=executor, config=SimpleNamespace(models={}))
    tool = _built_tool(ctx, _mapping(route))
    task = asyncio.create_task(tool(id="1", include="all"))
    await started.wait()

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    await asyncio.wait_for(finalized.wait(), timeout=1)


def test_resource_template_uri_and_generated_signature_are_route_derived() -> None:
    route = _route(
        path="/models/{model_id:path}", type_info=SimpleNamespace(parameters={"model_id": str})
    )
    executor = _Executor(ExecutionResult(status=200, data={}))
    ctx = SimpleNamespace(executor=executor, config=SimpleNamespace(models={}))
    server = FastMCP("fixture")
    mapping = _mapping(
        route,
        {"resource": "stackemic://models/{model_id}"},
    )
    template = register_template(server, ctx, mapping)

    assert mapping.uri == "stackemic://models/{model_id}"
    assert tuple(inspect.signature(template.fn).parameters) == ("model_id",)


@pytest.mark.asyncio
async def test_request_workspace_comes_from_mcp_roots(tmp_path: Path) -> None:
    context = SimpleNamespace(roots=[tmp_path.as_uri()])
    assert await resolve_mcp_workspace_path(context) == tmp_path.resolve()


@pytest.mark.asyncio
@pytest.mark.parametrize("directory_name", ["workspace with spaces", "workspace%20literal"])
async def test_mcp_file_root_decodes_url_once(
    tmp_path: Path,
    directory_name: str,
) -> None:
    root = tmp_path / directory_name
    root.mkdir()

    resolved = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=[root.as_uri()]),
    )

    assert resolved == root.resolve()


@pytest.mark.asyncio
@pytest.mark.skipif(os.name != "nt", reason="UNC paths use Windows file-URL semantics")
async def test_mcp_file_root_preserves_unc_authority() -> None:
    resolved = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=["file://server/share/workspace%20root"]),
    )

    assert resolved == Path(r"\\server\share\workspace root").resolve()


@pytest.mark.asyncio
async def test_mcp_root_overrides_stdio_launcher_default_workspace(
    tmp_path: Path,
) -> None:
    root = tmp_path / "root"
    default = tmp_path / "default"
    root.mkdir()
    default.mkdir()
    context = SimpleNamespace(roots=[root.as_uri()])

    resolved = await resolve_mcp_workspace_path(
        context,
        headers={"x-stackemic-default-workspace-path": str(default)},
    )

    assert resolved == root.resolve()


@pytest.mark.asyncio
async def test_explicit_workspace_header_overrides_root_and_launcher_default(
    tmp_path: Path,
) -> None:
    explicit = tmp_path / "explicit"
    root = tmp_path / "root"
    default = tmp_path / "default"
    for workspace in (explicit, root, default):
        workspace.mkdir()

    resolved = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=[root.as_uri()]),
        headers={
            "x-stackemic-workspace-path": str(explicit),
            "x-stackemic-default-workspace-path": str(default),
        },
    )

    assert resolved == explicit.resolve()


@pytest.mark.asyncio
async def test_stdio_launcher_workspace_is_used_when_request_has_no_root(
    tmp_path: Path,
) -> None:
    default = tmp_path / "default"
    default.mkdir()

    resolved = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=[]),
        headers={"x-stackemic-default-workspace-path": str(default)},
    )

    assert resolved == default.resolve()


@pytest.mark.asyncio
async def test_http_workspace_header_outside_roots_is_ignored(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()

    resolved = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=[]),
        headers={"x-stackemic-workspace-path": str(outside)},
        transport="streamable-http",
        workspace_roots=[allowed],
    )
    from_root = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=[outside.as_uri()]),
        transport="sse",
        workspace_roots=[allowed],
    )

    assert resolved is None
    assert from_root is None


@pytest.mark.asyncio
async def test_http_default_workspace_header_outside_the_roots_is_ignored(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()

    resolved = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=[]),
        headers={"x-stackemic-default-workspace-path": str(outside)},
        transport="streamable-http",
        workspace_roots=[allowed],
    )

    assert resolved is None


@pytest.mark.asyncio
async def test_http_workspace_header_inside_roots_is_used(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    inside = allowed / "project"
    inside.mkdir(parents=True)

    resolved = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=[]),
        headers={"x-stackemic-workspace-path": str(inside)},
        transport="streamable-http",
        workspace_roots=[allowed],
    )

    assert resolved == inside.resolve()


@pytest.mark.asyncio
async def test_stdio_workspace_header_is_not_limited_by_workspace_roots(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    resolved = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=[]),
        headers={"x-stackemic-workspace-path": str(outside)},
        transport="stdio",
        workspace_roots=[tmp_path / "allowed"],
    )

    assert resolved == outside.resolve()


@pytest.mark.asyncio
async def test_runtime_bridge_requests_keep_stdio_workspace_semantics(tmp_path: Path) -> None:
    from stackemic.core.contracts.workspace import RUNTIME_BRIDGE, RUNTIME_BRIDGE_STATE_KEY

    outside = tmp_path / "outside"
    outside.mkdir()
    root = SimpleNamespace(uri=outside.as_uri())

    bridged = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=[root], state={RUNTIME_BRIDGE_STATE_KEY: RUNTIME_BRIDGE}),
        headers={},
        transport="streamable-http",
        workspace_roots=[tmp_path / "allowed"],
    )
    forged = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=[root], state={RUNTIME_BRIDGE_STATE_KEY: True}),
        headers={},
        transport="streamable-http",
        workspace_roots=[tmp_path / "allowed"],
    )

    assert bridged == outside.resolve()
    assert forged is None


@pytest.mark.asyncio
async def test_http_tool_ignores_workspace_header_outside_roots(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"
    allowed.mkdir()
    outside.mkdir()
    executor = _Executor(ExecutionResult(status=200, data={"ok": True}))
    registry = SimpleNamespace(workspace_roots=lambda server: (allowed.resolve(),))
    ctx = SimpleNamespace(
        executor=executor,
        config=SimpleNamespace(models={}),
        output_name="fastmcp",
        bindings=SimpleNamespace(
            owner_app=SimpleNamespace(
                outputs={"fastmcp": SimpleNamespace(runtime_exports={"fastmcp": registry})}
            )
        ),
    )
    tool = _built_tool(ctx, _mapping(_route()))
    request_context = SimpleNamespace(
        headers={"x-stackemic-workspace-path": str(outside)},
        transport="streamable-http",
        roots=[],
        session_id="transport-session",
        request_id="request-1",
        client_id="client-1",
        client=None,
        get_state=lambda key: None,
        set_state=lambda key, value: None,
        delete_state=lambda key: None,
    )

    await tool(id="123", include="posts", _request_context=request_context)

    request = executor.requests[0]
    assert request.state.get("workspace_id") is None
    assert request.plugins["mcp"].session.workspace_path is None


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["relative", "/path/that/does/not/exist"])
async def test_invalid_stdio_launcher_workspace_is_ignored(value: str) -> None:
    resolved = await resolve_mcp_workspace_path(
        SimpleNamespace(roots=[]),
        headers={"x-stackemic-default-workspace-path": value},
    )

    assert resolved is None


def test_request_context_contains_only_transport_session_and_workspaces(tmp_path: Path) -> None:
    route = _route()
    context = SimpleNamespace(
        roots=[tmp_path.as_uri()],
        session_id="session",
        request_id="request",
        headers={},
        state=None,
    )
    payload = build_mcp_ctx(
        _mapping(route),
        context,
        current_workspace_path=str(tmp_path.resolve()),
    )

    assert payload.session.id == "session"
    assert payload.session.state.enabled is False
    assert payload.workspaces.current().workspace_path == str(tmp_path.resolve())
    assert "sessions" not in payload
    assert "broker" not in payload
    assert "trust" not in payload
    assert "extensions" not in payload


def test_workspace_manager_is_request_local_and_deduplicated(tmp_path: Path) -> None:
    manager = MCPWorkspacesManager([str(tmp_path), str(tmp_path)])
    assert manager.enabled is True
    assert [item.workspace_path for item in manager.list()] == [str(tmp_path)]
    assert manager.get(str(tmp_path)).workspace_path == str(tmp_path)
    assert manager.get("/missing") is None
