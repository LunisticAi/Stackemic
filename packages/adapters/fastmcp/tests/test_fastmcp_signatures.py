from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Annotated, Any, TypedDict, get_args, get_origin

import pytest
from fastmcp import Client, FastMCP
from fastmcp.tools.function_tool import FunctionTool
from pydantic import BaseModel, Field
from pydantic.fields import FieldInfo
from stackemic.adapters.fastmcp.content import (
    MCPToolContentPolicy,
    ToolContentSnapshotStore,
)
from stackemic.adapters.fastmcp.projection import map_endpoint_definition
from stackemic.adapters.fastmcp.runtime.signatures import public_argument_annotation
from stackemic.adapters.fastmcp.runtime.tools import apply_native_signature
from stackemic.adapters.sdk import ResolvedEndpointDefinition
from stackemic.core.contracts.config import RouteSpec, TypeInfo
from stackemic.runtime.serve.execution.response import ExecutionResult
from typing_extensions import is_typeddict

from packages.adapters.fastmcp.tests._registration import register_tool


class HealthResponse(BaseModel):
    status: str
    runtime: dict[str, Any]


class HealthPayload(TypedDict):
    status: str
    runtime: dict[str, Any]


def _route(return_type: Any) -> RouteSpec:
    return RouteSpec(
        id="health:Health:ready:GET:/health",
        owner="Health",
        method_name="ready",
        http_method="GET",
        path="/health",
        type_info=TypeInfo(parameters={}, return_type=return_type),
    )


def _mapping(route: Any, ctx: Any) -> Any:
    resolved = ResolvedEndpointDefinition(route=route, definition={})
    return map_endpoint_definition(resolved, ctx, server="default")[0]


def _projected_tool(return_type: Any) -> tuple[object, FunctionTool]:
    async def endpoint(**kwargs: Any) -> Any:
        del kwargs
        return {"status": "ready", "runtime": {"session": "active"}}

    route = _route(return_type)
    ctx = SimpleNamespace(routes=(route,), config=SimpleNamespace(models={}))
    projected = apply_native_signature(endpoint, _mapping(route, ctx))
    return projected, FunctionTool.from_function(projected)


def _inline_schema(snapshot_capable_schema: dict[str, Any] | None) -> dict[str, Any]:
    assert snapshot_capable_schema is not None
    assert snapshot_capable_schema["type"] == "object"
    assert snapshot_capable_schema["x-stackemic-snapshot-envelope"] is True
    inline_schema, snapshot_schema = snapshot_capable_schema["anyOf"]
    assert snapshot_schema["properties"]["kind"] == {
        "type": "string",
        "const": "stackemic.tool_result_snapshot",
    }
    assert snapshot_schema["required"] == [
        "kind",
        "version",
        "snapshot_id",
        "root",
        "resource",
    ]
    return inline_schema


def test_route_return_model_is_projected_as_fastmcp_output_schema() -> None:
    endpoint, tool = _projected_tool(HealthResponse)

    assert inspect.signature(endpoint).return_annotation is HealthResponse
    assert endpoint.__annotations__["return"] is HealthResponse
    assert tool.output_schema == {
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "runtime": {"type": "object", "additionalProperties": True},
        },
        "required": ["status", "runtime"],
    }


def test_open_mapping_return_type_keeps_structured_output_metadata() -> None:
    endpoint, tool = _projected_tool(dict[str, Any])

    assert inspect.signature(endpoint).return_annotation == dict[str, Any]
    assert endpoint.__annotations__["return"] == dict[str, Any]
    assert tool.output_schema == {"additionalProperties": True, "type": "object"}


def test_typing_typed_dict_is_projected_for_pydantic_compatibility() -> None:
    endpoint, tool = _projected_tool(HealthPayload)

    projected = inspect.signature(endpoint).return_annotation
    assert projected is not HealthPayload
    assert is_typeddict(projected)
    assert tool.output_schema == {
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "runtime": {"type": "object", "additionalProperties": True},
        },
        "required": ["status", "runtime"],
    }


def test_untyped_route_does_not_invent_output_schema() -> None:
    endpoint, tool = _projected_tool(None)

    assert inspect.signature(endpoint).return_annotation is inspect.Signature.empty
    assert "return" not in endpoint.__annotations__
    assert tool.output_schema is None


@pytest.mark.asyncio
async def test_registered_typed_endpoint_output_schema_tracks_decomposition_policy() -> None:
    route = SimpleNamespace(
        id="health-ready",
        owner="Health",
        method_name="ready",
        http_method="GET",
        path="/health/ready",
        doc={},
        options=SimpleNamespace(stream=False),
        type_info=SimpleNamespace(parameters={}, return_type=HealthResponse),
    )

    class Executor:
        async def execute(self, request: object) -> ExecutionResult:
            del request
            return ExecutionResult(
                status=200,
                data=HealthResponse(status="ready", runtime={"session": "active"}),
            )

    ctx = SimpleNamespace(
        app_name="health-test",
        routes=(route,),
        executor=Executor(),
        config=SimpleNamespace(models={}),
    )
    mapping = _mapping(route, ctx)
    server = FastMCP("health-test")
    register_tool(
        server,
        ctx,
        mapping,
        policy=MCPToolContentPolicy(decomposition="never"),
    )

    registered = await server.get_tool(mapping.name)
    assert registered is not None
    assert registered.output_schema == {
        "type": "object",
        "properties": {
            "status": {"type": "string"},
            "runtime": {"type": "object", "additionalProperties": True},
        },
        "required": ["status", "runtime"],
    }

    async with Client(server) as client:
        result = await client.call_tool(mapping.name, {})

    assert result.is_error is False
    assert result.structured_content == {
        "status": "ready",
        "runtime": {"session": "active"},
    }
    assert result.data is not None
    assert result.data.status == "ready"
    assert result.data.runtime == {"session": "active"}
    assert result.content[0].text == ("status: ready\nruntime:\n  session: active")

    fallback_server = FastMCP("health-fallback-test")
    register_tool(fallback_server, ctx, mapping)
    fallback_tool = await fallback_server.get_tool(mapping.name)
    assert fallback_tool is not None
    assert fallback_tool.output_schema == registered.output_schema

    adaptive_server = FastMCP("health-adaptive-test")
    adaptive_policy = MCPToolContentPolicy()
    register_tool(
        adaptive_server,
        ctx,
        mapping,
        policy=adaptive_policy,
        store=ToolContentSnapshotStore(adaptive_policy),
    )
    adaptive_tool = await adaptive_server.get_tool(mapping.name)
    assert adaptive_tool is not None
    assert _inline_schema(adaptive_tool.output_schema) == registered.output_schema

    async with Client(adaptive_server) as adaptive_client:
        adaptive_result = await adaptive_client.call_tool(mapping.name, {})

    assert adaptive_result.structured_content == {
        "status": "ready",
        "runtime": {"session": "active"},
    }
    assert adaptive_result.data == adaptive_result.structured_content


@pytest.mark.asyncio
async def test_typed_endpoint_snapshot_envelope_matches_published_union_schema() -> None:
    route = SimpleNamespace(
        id="health-large",
        owner="Health",
        method_name="large",
        http_method="GET",
        path="/health/large",
        doc={},
        options=SimpleNamespace(stream=False),
        type_info=SimpleNamespace(parameters={}, return_type=HealthResponse),
    )
    marker = "full-value-must-not-cross-transport-" * 2048

    class Executor:
        async def execute(self, request: object) -> ExecutionResult:
            del request
            return ExecutionResult(
                status=200,
                data=HealthResponse(status="ready", runtime={"payload": marker}),
            )

    ctx = SimpleNamespace(
        app_name="health-test",
        routes=(route,),
        executor=Executor(),
        config=SimpleNamespace(models={}),
    )
    mapping = _mapping(route, ctx)
    policy = MCPToolContentPolicy(decomposition="always")
    server = FastMCP("health-test")
    register_tool(
        server,
        ctx,
        mapping,
        policy=policy,
        store=ToolContentSnapshotStore(policy),
    )

    registered = await server.get_tool(mapping.name)
    assert registered is not None
    assert _inline_schema(registered.output_schema)["required"] == ["status", "runtime"]

    async with Client(server) as client:
        result = await client.call_tool(mapping.name, {})

    assert result.is_error is False
    assert result.structured_content is not None
    assert result.structured_content["kind"] == "stackemic.tool_result_snapshot"
    assert result.structured_content["root"] == {
        "status": "ready",
        "runtime": {"type": "object", "count": 1, "path": "/runtime"},
    }
    assert marker not in result.content[0].text
    assert marker not in str(result.structured_content)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("data", "value"),
    [
        (
            {"ok": True, "items": [{"id": "nested"}]},
            {"ok": True, "items": [{"id": "nested"}]},
        ),
        (
            HealthResponse(status="ready", runtime={"session": "active"}),
            {"status": "ready", "runtime": {"session": "active"}},
        ),
    ],
)
async def test_registered_untyped_result_returns_structured_content_without_schema(
    data: Any,
    value: dict[str, Any],
) -> None:
    route = SimpleNamespace(
        id="health-untyped",
        owner="Health",
        method_name="untyped",
        http_method="GET",
        path="/health/untyped",
        doc={},
        options=SimpleNamespace(stream=False),
        type_info=SimpleNamespace(parameters={}, return_type=None),
    )

    class Executor:
        async def execute(self, request: object) -> ExecutionResult:
            del request
            return ExecutionResult(status=200, data=data)

    ctx = SimpleNamespace(
        app_name="health-test",
        routes=(route,),
        executor=Executor(),
        config=SimpleNamespace(models={}),
    )
    mapping = _mapping(route, ctx)
    server = FastMCP("health-test")
    register_tool(server, ctx, mapping)

    registered = await server.get_tool(mapping.name)
    assert registered is not None
    assert registered.output_schema is None

    async with Client(server) as client:
        result = await client.call_tool(mapping.name, {})

    assert result.is_error is False
    assert result.structured_content == value
    assert result.data == value


@pytest.mark.asyncio
async def test_registered_typed_list_uses_fastmcp_result_wrapper() -> None:
    route = SimpleNamespace(
        id="health-list",
        owner="Health",
        method_name="items",
        http_method="GET",
        path="/health/items",
        doc={},
        options=SimpleNamespace(stream=False),
        type_info=SimpleNamespace(parameters={}, return_type=list[dict[str, str]]),
    )
    value = [{"id": "nested"}]

    class Executor:
        async def execute(self, request: object) -> ExecutionResult:
            del request
            return ExecutionResult(status=200, data=value)

    ctx = SimpleNamespace(
        app_name="health-test",
        routes=(route,),
        executor=Executor(),
        config=SimpleNamespace(models={}),
    )
    mapping = _mapping(route, ctx)
    server = FastMCP("health-test")
    register_tool(
        server,
        ctx,
        mapping,
        policy=MCPToolContentPolicy(decomposition="never"),
    )

    registered = await server.get_tool(mapping.name)
    assert registered is not None
    assert registered.output_schema == {
        "properties": {
            "result": {
                "items": {
                    "additionalProperties": {"type": "string"},
                    "type": "object",
                },
                "type": "array",
            }
        },
        "required": ["result"],
        "type": "object",
        "x-fastmcp-wrap-result": True,
    }

    async with Client(server) as client:
        result = await client.call_tool(mapping.name, {})

    assert result.is_error is False
    assert result.structured_content == {"result": value}
    assert result.data == value


def _described_metadata(annotation: Any) -> list[FieldInfo]:
    return [item for item in get_args(annotation)[1:] if isinstance(item, FieldInfo)]


def test_plain_annotation_gains_description_field_metadata() -> None:
    projected = public_argument_annotation(str, "Filter by completion state.")

    assert get_origin(projected) is Annotated
    assert get_args(projected)[0] is str
    (field,) = _described_metadata(projected)
    assert field.description == "Filter by completion state."
    assert field.metadata == []


def test_existing_field_metadata_is_copied_and_only_description_replaced() -> None:
    authored = Field(description="Authored wording.", ge=1)
    annotation = Annotated[int, "doc note", authored]

    projected = public_argument_annotation(annotation, "Public wording.")

    base, note, projected_field = get_args(projected)
    assert base is int
    assert note == "doc note"
    assert projected_field is not authored
    assert projected_field.description == "Public wording."
    assert list(projected_field.metadata) == list(authored.metadata)
    assert authored.description == "Authored wording."


def test_absent_description_keeps_annotation_untouched() -> None:
    annotated = Annotated[int, Field(ge=1)]

    assert public_argument_annotation(int, None) is int
    assert public_argument_annotation(annotated, None) is annotated


def test_suppression_strips_inherited_description_without_constraints() -> None:
    annotation = Annotated[int, Field(description="Inherited.", ge=1)]

    projected = public_argument_annotation(annotation, None)

    (field,) = _described_metadata(projected)
    assert field.description is None
    assert list(field.metadata) == [get_args(annotation)[1].metadata[0]]


def test_native_signature_publishes_described_parameter_annotations() -> None:
    route = RouteSpec(
        id="health:Health:ready:GET:/health/{title}",
        owner="Health",
        method_name="ready",
        http_method="GET",
        path="/health/{title}",
        type_info=TypeInfo(
            parameters={"title": str},
            parameter_descriptions={"title": "Short title."},
            return_type=HealthResponse,
        ),
    )

    async def endpoint(**kwargs: Any) -> Any:
        del kwargs

    ctx = SimpleNamespace(routes=(route,), config=SimpleNamespace(models={}))
    projected = apply_native_signature(endpoint, _mapping(route, ctx))

    parameter = inspect.signature(projected).parameters["title"]
    assert get_origin(parameter.annotation) is Annotated
    (field,) = _described_metadata(parameter.annotation)
    assert field.description == "Short title."
    assert projected.__annotations__["return"] is HealthResponse
