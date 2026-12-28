from __future__ import annotations

import json
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import MappingProxyType, SimpleNamespace

import pytest
from fastmcp import Client
from fastmcp.server.auth import AccessToken
from fastmcp.tools import ToolResult
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, ResourceLink, TextContent
from stackemic.adapters.fastmcp.content import (
    MCPToolContentPolicy,
    ToolContentSnapshotStore,
    _canonical_json,
    render_tool_result,
    snapshot_owner,
    snapshot_resources_supported,
)
from stackemic.adapters.fastmcp.projection import map_endpoint_definition
from stackemic.adapters.fastmcp.request.transport import _caller_principal
from stackemic.adapters.fastmcp.runtime.servers import build_one_fastmcp_server
from stackemic.adapters.fastmcp.specs import FastMCPServerSpec
from stackemic.adapters.sdk import ResolvedEndpointDefinition
from stackemic.runtime.serve.execution.response import ExecutionResult
from toon_format import decode as decode_toon


def text_of(result: ToolResult) -> str:
    assert isinstance(result, ToolResult)
    assert len(result.content) == 1
    assert isinstance(result.content[0], TextContent)
    return result.content[0].text


def _mapped(route, ctx, definition=None):
    resolved = ResolvedEndpointDefinition(route=route, definition=definition or {})
    return map_endpoint_definition(resolved, ctx, server="default")[0]


def test_policy_defaults_are_public_and_stable() -> None:
    assert MCPToolContentPolicy() == MCPToolContentPolicy(
        encoding="toon",
        decomposition="adaptive",
        threshold_bytes=32768,
        object_page_size=50,
        array_page_size=50,
        snapshot_ttl_seconds=600,
        max_snapshots=128,
        max_snapshot_bytes=16777216,
        max_total_snapshot_bytes=67108864,
        snapshot_uri_template=("stackemic://tool-results/{snapshot_id}{?path,page,page_size}"),
    )


@pytest.mark.parametrize("ttl", [math.nan, math.inf, -math.inf])
def test_policy_rejects_non_finite_snapshot_ttl(ttl: float) -> None:
    with pytest.raises(ValueError, match="positive number"):
        MCPToolContentPolicy(snapshot_ttl_seconds=ttl)


@pytest.mark.parametrize(
    ("protocol_version", "supported"),
    [
        (None, False),
        ("2024-11-05", False),
        ("2025-03-26", False),
        ("2025-06-18", True),
        ("2025-11-25", True),
        ("2099-01-01", True),
        ("invalid", False),
    ],
)
def test_snapshot_resource_links_require_supported_protocol(
    protocol_version: str | None,
    supported: bool,
) -> None:
    assert (
        snapshot_resources_supported(SimpleNamespace(protocol_version=protocol_version))
        is supported
    )


def test_policy_rejects_invalid_snapshot_uri_template() -> None:
    with pytest.raises(ValueError, match="snapshot_uri_template"):
        MCPToolContentPolicy(snapshot_uri_template="stackemic://tool-results/{snapshot_id}")


def test_snapshot_owner_never_uses_shared_client_application_name() -> None:
    assert snapshot_owner(SimpleNamespace(client_id="shared-client")) is None
    assert snapshot_owner(SimpleNamespace(session_id="session-1")) == "session_id:session-1"
    authorized = snapshot_owner(SimpleNamespace(session_id="shared-session", principal="first"))
    other_principal = snapshot_owner(
        SimpleNamespace(session_id="shared-session", principal="second")
    )
    assert authorized is not None
    assert other_principal is not None
    assert authorized != other_principal


def test_snapshot_owner_requires_stable_streamable_http_identity() -> None:
    transient = SimpleNamespace(
        transport="streamable-http",
        session_id="request-local-session",
        headers={},
    )
    stable = SimpleNamespace(
        transport="streamable-http",
        session_id="request-local-session",
        headers={"Mcp-Session-Id": "negotiated-session"},
    )

    assert snapshot_owner(transient) is None
    assert snapshot_owner(stable) == "session_id:negotiated-session"


def test_snapshot_store_allows_same_principal_across_sessions() -> None:
    policy = MCPToolContentPolicy()
    store = ToolContentSnapshotStore(policy)
    first_owner = snapshot_owner(
        SimpleNamespace(
            session_id="session-1",
            principal="shared-principal",
        )
    )
    second_owner = snapshot_owner(
        SimpleNamespace(
            session_id="session-2",
            principal="shared-principal",
        )
    )
    snapshot_id = store.put({"value": "shared"}, owner=first_owner)

    assert second_owner == first_owner
    assert store.read(snapshot_id, owner=second_owner) == {"value": "shared"}


def test_server_store_keeps_large_result_inline_without_request_identity() -> None:
    policy = MCPToolContentPolicy(decomposition="always")

    result = render_tool_result(
        {"secret": "preserved"},
        policy,
        ToolContentSnapshotStore(policy),
        owner=None,
        snapshot_resources=True,
    )

    assert decode_toon(text_of(result)) == {"secret": "preserved"}


def test_default_render_uses_one_toon_text_block() -> None:
    value = {
        "name": "Ada",
        "active": True,
        "items": [{"id": "nested"}],
    }
    result = render_tool_result(value)

    assert text_of(result) == "name: Ada\nactive: true\nitems[1]{id}:\n  nested"
    assert result.structured_content == value


@pytest.mark.parametrize("value", [[{"id": "nested"}], "ready", 7, None])
def test_top_level_non_object_result_uses_fastmcp_result_wrapper(value: object) -> None:
    result = render_tool_result(value, MCPToolContentPolicy(encoding="json"))

    assert json.loads(text_of(result)) == value
    assert result.structured_content == {"result": value}


def test_json_encoding_is_compact_and_lossless() -> None:
    value = {"name": "Ada", "items": [1, "two", False], "empty": {}}

    result = render_tool_result(value, MCPToolContentPolicy(encoding="json"))

    assert text_of(result) == '{"name":"Ada","items":[1,"two",false],"empty":{}}'
    assert json.loads(text_of(result)) == value


def test_toon_encoder_failure_falls_back_to_compact_json(monkeypatch: pytest.MonkeyPatch) -> None:
    import stackemic.adapters.fastmcp.content as content

    monkeypatch.setattr(
        content, "encode_toon", lambda value: (_ for _ in ()).throw(ValueError("bad toon"))
    )
    value = {"message": "preserve", "values": [1, 2]}

    assert text_of(render_tool_result(value)) == '{"message":"preserve","values":[1,2]}'


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_non_finite_values_fail_instead_of_silently_becoming_null(value: float) -> None:
    with pytest.raises(ValueError, match="non-finite"):
        render_tool_result({"value": value})


def test_threshold_and_decomposition_modes_control_snapshot_envelope() -> None:
    value = {"nested": {"value": "x"}, "number": 1}
    policy = MCPToolContentPolicy(threshold_bytes=1)

    result = render_tool_result(
        value,
        policy,
        ToolContentSnapshotStore(policy),
        owner="test",
        snapshot_resources=True,
    )
    assert len(result.content) == 2
    assert isinstance(result.content[1], ResourceLink)
    envelope = decode_toon(result.content[0].text)
    assert envelope["kind"] == "stackemic.tool_result_snapshot"
    assert envelope["version"] == 1
    assert isinstance(envelope["snapshot_id"], str) and envelope["snapshot_id"]
    assert envelope["root"] == {
        "number": 1,
        "nested": {"type": "object", "count": 1, "path": "/nested"},
    }
    expected_uri = f"stackemic://tool-results/{envelope['snapshot_id']}"
    assert envelope["resource"] == {"uri": expected_uri}
    assert str(result.content[1].uri) == expected_uri
    assert result.content[1].meta == {
        "namespace": "stackemic",
        "kind": "infrastructure",
        "purpose": "tool-result-snapshot-reader",
    }
    assert result.structured_content == envelope

    assert (
        decode_toon(text_of(render_tool_result(value, MCPToolContentPolicy(decomposition="never"))))
        == value
    )
    always_policy = MCPToolContentPolicy(decomposition="always")
    always_result = render_tool_result(
        value,
        always_policy,
        ToolContentSnapshotStore(always_policy),
        owner="test",
        snapshot_resources=True,
    )
    always = decode_toon(always_result.content[0].text)
    assert always["kind"] == "stackemic.tool_result_snapshot"


def test_snapshot_candidate_stays_inline_for_unsupported_protocol() -> None:
    value = {"value": "large"}
    result = render_tool_result(
        value,
        MCPToolContentPolicy(decomposition="always"),
        owner="test",
        snapshot_resources=False,
    )

    assert decode_toon(text_of(result)) == value
    assert result.structured_content == value


def test_snapshot_candidate_stays_inline_without_shared_store() -> None:
    value = {"value": "large"}
    result = render_tool_result(
        value,
        MCPToolContentPolicy(decomposition="always"),
        owner="test",
        snapshot_resources=True,
    )

    assert decode_toon(text_of(result)) == value
    assert result.structured_content == value
    assert not any(isinstance(item, ResourceLink) for item in result.content)


def test_adaptive_threshold_decomposes_only_above_encoded_byte_limit() -> None:
    value = {"value": "x"}
    inline_size = len(text_of(render_tool_result(value, MCPToolContentPolicy(encoding="json"))))

    at_limit = render_tool_result(
        value,
        MCPToolContentPolicy(encoding="json", threshold_bytes=inline_size),
    )
    above_policy = MCPToolContentPolicy(encoding="json", threshold_bytes=inline_size - 1)
    above_limit = render_tool_result(
        value,
        above_policy,
        ToolContentSnapshotStore(above_policy),
        owner="test",
        snapshot_resources=True,
    )

    assert json.loads(text_of(at_limit)) == value
    assert json.loads(above_limit.content[0].text)["kind"] == "stackemic.tool_result_snapshot"


def test_decomposed_result_replaces_full_wire_structured_content_with_envelope() -> None:
    marker = "full-value-must-not-cross-transport-" * 2048
    value = {"records": [{"payload": marker}]}
    policy = MCPToolContentPolicy(decomposition="always")
    result = render_tool_result(
        value,
        policy,
        ToolContentSnapshotStore(policy),
        owner="test",
        snapshot_resources=True,
    )
    wire = CallToolResult(
        content=result.content,
        structuredContent=result.structured_content,
    ).model_dump_json(by_alias=True, exclude_none=True)

    assert result.structured_content == decode_toon(result.content[0].text)
    assert result.structured_content["kind"] == "stackemic.tool_result_snapshot"
    assert marker not in wire
    assert len(wire.encode("utf-8")) < 4096


def test_decomposed_result_summarizes_large_selected_scalar_values() -> None:
    marker = "large-scalar-must-not-cross-transport-" * 2048
    policy = MCPToolContentPolicy(decomposition="always")
    store = ToolContentSnapshotStore(policy)
    scalar_summary = {"type": "string", "path": "", "length": len(marker)}
    cases = (
        (marker, scalar_summary),
        ({"payload": marker}, {"payload": scalar_summary | {"path": "/payload"}}),
        ([marker], [scalar_summary | {"path": "/0"}]),
    )

    for value, expected_root in cases:
        result = render_tool_result(
            value,
            policy,
            store,
            owner="test",
            snapshot_resources=True,
        )
        envelope = result.structured_content
        assert envelope is not None
        wire = CallToolResult(
            content=result.content,
            structuredContent=envelope,
        ).model_dump_json(by_alias=True, exclude_none=True)

        assert envelope["root"] == expected_root
        assert marker not in wire
        assert store.read(envelope["snapshot_id"], owner="test") == value


def test_snapshot_store_reads_scalars_and_immediate_views_without_data_loss() -> None:
    value = {
        "name": "Ada",
        "profile": {"city": "Paris", "language": "Python"},
        "rows": [{"id": 1, "value": "one"}, {"id": 2, "value": "two"}],
        "literal/key": {"~name": "tilde"},
    }
    store = ToolContentSnapshotStore()
    snapshot_id = store.put(value)
    value["name"] = "changed"
    value["rows"].append({"id": 3})

    assert store.read(snapshot_id, path="/name") == "Ada"
    assert store.read(snapshot_id, path="/profile") == {"city": "Paris", "language": "Python"}
    assert store.read(snapshot_id, path="/rows/1/value") == "two"
    assert store.read(snapshot_id, path="/literal~1key/~0name") == "tilde"
    assert store.read(snapshot_id, path="") == {
        "name": "Ada",
        "profile": {"type": "object", "count": 2, "path": "/profile"},
        "rows": {"type": "array", "count": 2, "path": "/rows"},
        "literal/key": {"type": "object", "count": 1, "path": "/literal~1key"},
    }


def test_snapshot_store_paginates_objects_and_arrays_with_configured_bounds() -> None:
    value = {"a": 1, "b": 2, "c": 3, "rows": list(range(5))}
    store = ToolContentSnapshotStore(MCPToolContentPolicy(object_page_size=2, array_page_size=2))
    snapshot_id = store.put(value)

    assert store.read(snapshot_id, path="", page=1) == {
        "a": 1,
        "b": 2,
    }
    assert store.read(snapshot_id, path="", page=2) == {
        "c": 3,
        "rows": {"type": "array", "count": 5, "path": "/rows"},
    }
    assert store.read(snapshot_id, path="/rows", page=1) == [0, 1]
    assert store.read(snapshot_id, path="/rows", page=2) == [2, 3]
    assert store.read(snapshot_id, path="/rows", page=3) == [4]


def test_recursive_reads_reconstruct_original_object_and_array_order() -> None:
    value = {"groups": [{"name": "first", "values": [1, 2]}, {"name": "second", "values": [3, 4]}]}
    store = ToolContentSnapshotStore(MCPToolContentPolicy(array_page_size=1))
    snapshot_id = store.put(value)

    rebuilt = {
        "groups": [
            {
                "name": store.read(snapshot_id, path=f"/groups/{index}/name"),
                "values": [
                    store.read(snapshot_id, path=f"/groups/{index}/values/{item}")
                    for item in range(2)
                ],
            }
            for index in range(2)
        ]
    }
    assert rebuilt == value


@pytest.mark.parametrize("path", ["/missing", "/rows/nope", "/rows/9", "/rows/0/x"])
def test_snapshot_store_rejects_missing_or_invalid_paths(path: str) -> None:
    store = ToolContentSnapshotStore()
    snapshot_id = store.put({"rows": [1]})

    with pytest.raises((KeyError, ValueError)):
        store.read(snapshot_id, path=path)


def test_snapshot_store_rejects_invalid_pagination_and_unknown_or_expired_ids() -> None:
    store = ToolContentSnapshotStore(MCPToolContentPolicy(snapshot_ttl_seconds=0.01))
    snapshot_id = store.put({"items": [1, 2]})

    with pytest.raises(ValueError):
        store.read(snapshot_id, path="/items", page=0)
    with pytest.raises(ValueError):
        store.read(snapshot_id, path="/items", page_size=0)
    with pytest.raises(KeyError):
        store.read("unknown", path="")
    time.sleep(0.02)
    with pytest.raises(KeyError):
        store.read(snapshot_id, path="")


def test_snapshot_size_errors_name_the_tool_and_both_sizes() -> None:
    policy = MCPToolContentPolicy(
        decomposition="always",
        max_snapshot_bytes=64,
        max_total_snapshot_bytes=128,
    )
    store = ToolContentSnapshotStore(policy)
    value = {"rows": ["x" * 20 for _ in range(10)]}

    with pytest.raises(ValueError) as raised:
        render_tool_result(
            value,
            policy,
            store,
            owner="owner",
            snapshot_resources=True,
            tool_name="reports_export",
        )

    message = str(raised.value)
    assert "reports_export" in message
    assert "max_snapshot_bytes (64 bytes)" in message
    assert f"{len(json.dumps(value, separators=(',', ':')))} bytes" in message

    with pytest.raises(ValueError, match=r"Tool result is \d+ bytes"):
        store.put(value)


def test_snapshot_store_enforces_size_and_lru_capacity() -> None:
    policy = MCPToolContentPolicy(
        max_snapshots=2, max_snapshot_bytes=10, max_total_snapshot_bytes=20
    )
    store = ToolContentSnapshotStore(policy)

    with pytest.raises(ValueError):
        store.put({"too": "large"})

    first = store.put(1)
    second = store.put(2)
    assert store.read(first, path="") == 1
    third = store.put(3)
    with pytest.raises(KeyError):
        store.read(second, path="")
    assert store.read(first, path="") == 1
    assert store.read(third, path="") == 3


@pytest.mark.asyncio
async def test_generated_server_exposes_domain_tool_and_lossless_snapshot_resource() -> None:
    route = SimpleNamespace(
        id="reports-list",
        owner="Reports",
        method_name="list",
        http_method="POST",
        path="/reports",
        doc={},
        options=SimpleNamespace(stream=False),
        type_info=SimpleNamespace(parameters={}, return_type=dict),
    )
    value = {
        "status": "ready",
        "items": [
            {"id": 1, "label": "one"},
            {"id": 2, "label": "two"},
        ],
    }

    class Executor:
        async def execute(self, request: object) -> ExecutionResult:
            del request
            return ExecutionResult(status=200, data=value)

    ctx = SimpleNamespace(
        app_name="reports",
        routes=(route,),
        executor=Executor(),
        config=SimpleNamespace(models={}),
    )
    spec = FastMCPServerSpec(server="default")
    mapping = _mapped(route, ctx)
    policy = MCPToolContentPolicy(
        decomposition="always",
        object_page_size=1,
        array_page_size=1,
    )
    server = build_one_fastmcp_server(ctx, spec, (mapping,), tool_content=policy).server

    async with Client(server) as client:
        assert [tool.name for tool in await client.list_tools()] == [mapping.name]
        templates = await client.list_resource_templates()
        assert [str(template.uri_template) for template in templates] == [
            policy.snapshot_uri_template
        ]

        first = await client.call_tool(mapping.name, {})
        envelope = decode_toon(first.content[0].text)
        link = next(item for item in first.content if isinstance(item, ResourceLink))
        first_items = await client.read_resource(f"{link.uri}?path=%2Fitems&page=1")
        second_items = await client.read_resource(f"{link.uri}?path=%2Fitems&page=2")
        with pytest.raises(MCPError) as invalid_path:
            await client.read_resource(f"{link.uri}?path=%2Fmissing")
        with pytest.raises(MCPError) as invalid_page:
            await client.read_resource(f"{link.uri}?path=%2Fitems&page=0")
        with pytest.raises(MCPError) as unknown_snapshot:
            await client.read_resource("stackemic://tool-results/rs_unknown")

    async with Client(server) as other_client:
        with pytest.raises(MCPError) as exc_info:
            await other_client.read_resource(f"{link.uri}?path=%2Fitems")

    assert first.structured_content == envelope
    assert envelope["root"] == {"status": "ready"}
    assert envelope["pagination"]["has_next"] is True
    assert decode_toon(first_items[0].text)["value"] == [
        {
            "type": "object",
            "count": 2,
            "path": "/items/0",
            "resource_uri": f"{link.uri}?path=%2Fitems%2F0",
        }
    ]
    assert decode_toon(second_items[0].text)["value"] == [
        {
            "type": "object",
            "count": 2,
            "path": "/items/1",
            "resource_uri": f"{link.uri}?path=%2Fitems%2F1",
        }
    ]
    assert exc_info.value.error.data["detail"] == {
        "code": "mcp_tool_result_snapshot_invalid",
        "message": "Tool result snapshot is unavailable.",
        "status": 422,
    }
    assert unknown_snapshot.value.error.data["detail"] == exc_info.value.error.data["detail"]
    assert invalid_path.value.error.data["detail"] == {
        "code": "mcp_tool_result_snapshot_invalid",
        "message": "Snapshot path does not exist: '/missing'.",
        "status": 422,
    }
    assert invalid_page.value.error.data["detail"]["status"] == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["empty", "resource", "prompt", "disabled", "never"])
async def test_server_without_active_snapshot_tool_has_no_infrastructure_template(
    kind: str,
) -> None:
    route = SimpleNamespace(
        id="reports-status",
        owner="Reports",
        method_name="status",
        http_method="POST",
        path="/reports/status",
        doc={},
        options=SimpleNamespace(stream=False),
        type_info=SimpleNamespace(parameters={}, return_type=dict),
    )

    class Executor:
        async def execute(self, request: object) -> ExecutionResult:
            del request
            return ExecutionResult(status=200, data={"status": "ready"})

    ctx = SimpleNamespace(
        app_name="reports",
        routes=(route,),
        executor=Executor(),
        config=SimpleNamespace(models={}),
    )
    spec = FastMCPServerSpec(server="default")
    mapping = _mapped(route, ctx)
    mappings = ()
    if kind == "resource":
        mappings = (replace(mapping, kind="resource", uri="stackemic://reports/status"),)
    elif kind == "prompt":
        mappings = (replace(mapping, kind="prompt"),)
    elif kind == "disabled":
        mappings = (replace(mapping, enabled=False),)
    elif kind == "never":
        mappings = (
            replace(
                mapping,
                tool_content=MappingProxyType({"decomposition": "never"}),
            ),
        )

    server = build_one_fastmcp_server(ctx, spec, mappings).server

    assert await server.list_resource_templates() == []
    assert "stackemic.read_tool_result" not in {tool.name for tool in await server.list_tools()}


@pytest.mark.asyncio
async def test_per_tool_snapshot_override_registers_one_resource_template() -> None:
    route = SimpleNamespace(
        id="reports-status",
        owner="Reports",
        method_name="status",
        http_method="POST",
        path="/reports/status",
        doc={},
        options=SimpleNamespace(stream=False),
        type_info=SimpleNamespace(parameters={}, return_type=dict),
    )
    ctx = SimpleNamespace(
        app_name="reports",
        routes=(route,),
        executor=SimpleNamespace(),
        config=SimpleNamespace(models={}),
    )
    spec = FastMCPServerSpec(server="default")
    mapping = _mapped(route, ctx)
    adaptive = replace(
        mapping,
        tool_content=MappingProxyType({"decomposition": "adaptive"}),
    )
    never = replace(
        mapping,
        name="reports.other",
        tool_content=MappingProxyType({"decomposition": "never"}),
    )

    server = build_one_fastmcp_server(
        ctx,
        spec,
        (adaptive, never),
        tool_content=MCPToolContentPolicy(decomposition="never"),
    ).server

    templates = await server.list_resource_templates()
    assert len(templates) == 1
    assert str(templates[0].uri_template) == MCPToolContentPolicy().snapshot_uri_template


def test_snapshot_resource_namespace_collision_fails_before_publication() -> None:
    route = SimpleNamespace(
        id="reports-status",
        owner="Reports",
        method_name="status",
        http_method="POST",
        path="/reports/status",
        doc={},
        options=SimpleNamespace(stream=False),
        type_info=SimpleNamespace(parameters={}, return_type=dict),
    )
    ctx = SimpleNamespace(
        app_name="reports",
        routes=(route,),
        executor=SimpleNamespace(),
        config=SimpleNamespace(models={}),
    )
    spec = FastMCPServerSpec(server="default")
    mapping = _mapped(route, ctx)
    resource = replace(
        mapping,
        kind="resource",
        uri="stackemic://tool-results/application-data",
    )

    with pytest.raises(ValueError, match="snapshot infrastructure namespace"):
        build_one_fastmcp_server(ctx, spec, (mapping, resource))


@pytest.mark.asyncio
async def test_removed_reader_name_is_available_to_application_tools() -> None:
    route = SimpleNamespace(
        id="reports-status",
        owner="Reports",
        method_name="status",
        http_method="POST",
        path="/reports/status",
        doc={},
        options=SimpleNamespace(stream=False),
        type_info=SimpleNamespace(parameters={}, return_type=dict),
    )
    ctx = SimpleNamespace(
        app_name="reports",
        routes=(route,),
        executor=SimpleNamespace(),
        config=SimpleNamespace(models={}),
    )
    spec = FastMCPServerSpec(server="default")
    mapping = replace(
        _mapped(route, ctx),
        name="stackemic.read_tool_result",
        tool_content=MappingProxyType({"decomposition": "never"}),
    )

    server = build_one_fastmcp_server(ctx, spec, (mapping,)).server

    assert [tool.name for tool in await server.list_tools()] == ["stackemic.read_tool_result"]


@pytest.mark.asyncio
async def test_per_tool_content_override_wins_over_server_policy() -> None:
    route = SimpleNamespace(
        id="reports-status",
        owner="Reports",
        method_name="status",
        http_method="POST",
        path="/reports/status",
        doc={},
        options=SimpleNamespace(stream=False),
        type_info=SimpleNamespace(parameters={}, return_type=dict),
    )

    class Executor:
        async def execute(self, request: object) -> ExecutionResult:
            del request
            return ExecutionResult(status=200, data={"status": "ready"})

    ctx = SimpleNamespace(
        app_name="reports",
        routes=(route,),
        executor=Executor(),
        config=SimpleNamespace(models={}),
    )
    spec = FastMCPServerSpec(server="default")
    mapping = _mapped(
        route,
        ctx,
        {"tool_content": {"encoding": "json"}},
    )
    server = build_one_fastmcp_server(
        ctx,
        spec,
        (mapping,),
        tool_content=MCPToolContentPolicy(encoding="toon"),
    ).server

    async with Client(server) as client:
        result = await client.call_tool(mapping.name, {})

    assert result.content[0].text == '{"status":"ready"}'


def test_snapshot_owner_scopes_modern_protocol_connections_by_client_channel() -> None:
    from stackemic.adapters.fastmcp.content import snapshot_owner

    class _Channel:
        """Stands in for the SDK connection outbound channel of one client."""

    def _request(channel: object, request_id: str) -> SimpleNamespace:
        # 2026-07-28 connections mint a new session id per request, but one
        # client keeps one outbound channel across its requests.
        session = SimpleNamespace(_connection=SimpleNamespace(outbound=channel))
        return SimpleNamespace(
            transport="mcp",
            protocol_version="2026-07-28",
            session_id=request_id,
            session=session,
            headers={},
        )

    client_a = _Channel()
    client_b = _Channel()
    assert snapshot_owner(_request(client_a, "request-1")) == snapshot_owner(
        _request(client_a, "request-2")
    )
    assert snapshot_owner(_request(client_a, "request-1")) != snapshot_owner(
        _request(client_b, "request-3")
    )

    http = SimpleNamespace(
        transport="streamable-http", protocol_version="2026-07-28", session_id="x", headers={}
    )
    assert snapshot_owner(http) is None

    legacy = SimpleNamespace(
        transport="mcp", protocol_version="2025-06-18", session_id="session-1", headers={}
    )
    assert snapshot_owner(legacy) == "session_id:session-1"


def test_snapshot_owner_gives_one_token_per_channel_under_parallel_requests() -> None:
    class _Channel:
        pass

    barrier = threading.Barrier(16, timeout=20)

    def owner(channel: object) -> str | None:
        session = SimpleNamespace(_connection=SimpleNamespace(outbound=channel))
        request = SimpleNamespace(
            transport="mcp", protocol_version="2026-07-28", session=session, headers={}
        )
        barrier.wait()
        return snapshot_owner(request)

    with ThreadPoolExecutor(max_workers=16) as pool:
        for _ in range(50):
            channel = _Channel()
            assert len(set(pool.map(owner, [channel] * 16, timeout=60))) == 1


def test_canonical_json_writes_integers_above_64_bits() -> None:
    assert _canonical_json({"n": 2**70}) == (b'{"n":1180591620717411303424}', {"n": 2**70})


def _owner_of(monkeypatch: pytest.MonkeyPatch, token: str, **identity: object) -> str | None:
    """The snapshot owner of a request whose provider accepted ``token``."""

    access = AccessToken(
        token=token,
        client_id=str(identity.get("client_id", "client")),
        scopes=[],
        subject=identity.get("sub"),
        claims={key: value for key, value in identity.items() if key in {"sub", "iss"}},
    )
    monkeypatch.setattr("fastmcp.server.sessions.get_access_token", lambda: access)
    principal = _caller_principal({"authorization": f"Bearer {token}"})
    return snapshot_owner(SimpleNamespace(principal=principal))


def test_a_refreshed_token_keeps_its_snapshots(monkeypatch: pytest.MonkeyPatch) -> None:
    identity = {"sub": "user-1", "iss": "https://idp.example"}
    first = _owner_of(monkeypatch, "first", **identity)

    assert _owner_of(monkeypatch, "refreshed", **identity) == first
    assert _owner_of(monkeypatch, "first", sub="user-2", iss="https://idp.example") != first


def test_callers_of_one_client_without_a_subject_stay_separate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _owner_of(monkeypatch, "first") != _owner_of(monkeypatch, "second")
