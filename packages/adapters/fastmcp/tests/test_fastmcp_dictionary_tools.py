"""Native FastMCP tool registration over the resolved dictionary contract.

Covers native input schemas, invocation through a native in-process client,
protected hidden bindings, public aliases, enabled visibility, and the
omitted-versus-explicit-null ``output_schema`` distinction.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Annotated, Any

import pytest
from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field
from stackemic import POST, BaseModel, Stack
from stackemic.adapters.fastmcp.content import MCPToolContentPolicy, ToolContentSnapshotStore
from stackemic.adapters.fastmcp.projection import map_endpoint_definitions
from stackemic.adapters.fastmcp.projection.options import MCP_EXTENSION_FIELDS
from stackemic.adapters.fastmcp.runtime.tools import _invoke_tool
from stackemic.adapters.sdk import (
    EndpointBindingError,
    execution_error_result,
    resolve_endpoint_definitions,
)
from stackemic.runtime.serve.execution.response import ExecutionResult
from stackemic.schema import Mapped, String, mapped_column

from packages.adapters.fastmcp.tests._registration import register_tool


class _Executor:
    def __init__(self, result: ExecutionResult | None = None) -> None:
        self.result = result or ExecutionResult(status=200, data={"ok": True})
        self.requests: list[Any] = []

    async def execute(self, request: Any) -> ExecutionResult:
        # Like the runtime executor for an admitted caller: rejected input is
        # reported and the endpoint never runs.
        self.requests.append(request)
        if request.input_error is not None:
            return execution_error_result(
                request.input_error, request.route_spec, debug_errors=False
            )
        return self.result


def _input_error_codes(executor: _Executor) -> list[str]:
    return [request.input_error.code for request in executor.requests]


def _stack():
    class DictionaryTools(Stack(BaseModel)):
        __tablename__ = "dictionary_tools_items"
        title: Mapped[str]

        @POST("create")
        def create(self, title: str, dedupe: bool = False, realm: str = "core") -> dict[str, Any]:
            """Create a task item."""
            return {"title": title, "dedupe": dedupe, "realm": realm}

    return DictionaryTools


def _route():
    stack = _stack()
    return next(route for route in stack.get_config().routes if route.method_name == "create")


def _mutable_route():
    class DictionaryMutableTools(Stack(BaseModel)):
        __tablename__ = "dictionary_mutable_tools_items"
        title: Mapped[str]

        @POST("mutate")
        def mutate(self, state: dict[str, list[str]]) -> dict[str, list[str]]:
            return state

    return next(
        route
        for route in DictionaryMutableTools.get_config().routes
        if route.method_name == "mutate"
    )


def _path_route():
    class DictionaryPathTools(Stack(BaseModel)):
        __tablename__ = "dictionary_path_tools_items"
        title: Mapped[str]

        @POST("read/{item_id}")
        def read(
            self,
            item_id: int,
            marker: str | None,
            realm: str = "core",
        ) -> dict[str, Any]:
            return {"item_id": item_id, "marker": marker, "realm": realm}

    return next(
        route for route in DictionaryPathTools.get_config().routes if route.method_name == "read"
    )


def _mapping(route, definition=None):
    executor = _Executor()
    ctx = SimpleNamespace(routes=(route,), executor=executor)
    resolved = resolve_endpoint_definitions(
        ctx,
        None if definition is None else {str(route.id): definition},
        interface="mcp",
        surface_name="test",
        extension_fields=MCP_EXTENSION_FIELDS,
    )
    (mapping,) = map_endpoint_definitions(resolved, ctx, server="test", surface_name="test")
    return ctx, mapping


def _server_for(route, definition=None):
    ctx, mapping = _mapping(route, definition)
    server = FastMCP("dictionary-tools")
    native_tool = register_tool(server, ctx, mapping)
    return ctx, mapping, server, native_tool


async def test_native_schema_uses_public_names_and_omits_hidden_arguments() -> None:
    route = _route()
    definition = {
        "arguments": {
            "title": {"name": "task_title"},
            "realm": {"hidden": True},
        }
    }
    ctx, mapping, server, native_tool = _server_for(route, definition)

    assert sorted(native_tool.parameters["properties"]) == ["dedupe", "task_title"]
    assert native_tool.parameters["required"] == ["task_title"]

    async with Client(server) as client:
        result = await client.call_tool(mapping.name, {"task_title": "Ada", "dedupe": True})

    assert not result.is_error
    (request,) = ctx.executor.requests
    assert request.payload == {
        "title": "Ada",
        "dedupe": True,
        "realm": "core",
    }


async def test_path_default_is_optional_in_schema_and_bound_on_omission() -> None:
    route = _path_route()
    required_definition = {"arguments": {"realm": {"hidden": True}}}
    required_ctx, required_mapping, required_server, required_tool = _server_for(
        route, required_definition
    )
    default_definition = {
        "arguments": {
            "item_id": {"default": 3},
            "realm": {"hidden": True},
        }
    }
    default_ctx, default_mapping, default_server, default_tool = _server_for(
        route, default_definition
    )

    assert required_tool.parameters["required"] == ["item_id", "marker"]
    assert default_tool.parameters["required"] == ["marker"]
    assert default_tool.parameters["properties"]["item_id"]["default"] == 3
    assert "realm" not in default_tool.parameters["properties"]

    async with Client(required_server) as client:
        with pytest.raises(ToolError, match="item_id"):
            await client.call_tool(required_mapping.name, {"marker": "required"})
    assert _input_error_codes(required_ctx.executor) == ["request_validation_failed"]

    async with Client(default_server) as client:
        omitted = await client.call_tool(default_mapping.name, {"marker": None})
    assert omitted.is_error is False
    (request,) = default_ctx.executor.requests
    assert request.payload == {"item_id": 3, "marker": None, "realm": "core"}


def _invoke(ctx, mapping, kwargs):
    policy = MCPToolContentPolicy()
    return _invoke_tool(ctx, mapping, kwargs, policy=policy, store=ToolContentSnapshotStore(policy))


async def test_hidden_arguments_reject_caller_supplied_values_before_execution() -> None:
    route = _route()
    definition = {"arguments": {"realm": {"hidden": True}}}
    ctx, mapping, _server, _tool = _server_for(route, definition)

    outcome = await _invoke(ctx, mapping, {"title": "Ada", "realm": "evil"})

    assert _input_error_codes(ctx.executor) == ["invalid_mcp_arguments"]
    assert ctx.executor.requests[0].payload == {}
    assert outcome.is_error is True
    assert outcome.structured_content["detail"]["code"] == "invalid_mcp_arguments"
    assert "realm" in outcome.structured_content["detail"]["message"]
    errors = outcome.structured_content["detail"]["details"]["errors"]
    assert [error["field"] for error in errors] == ["realm"]


async def test_unexpected_input_keys_reject_before_the_endpoint_runs() -> None:
    route = _route()
    ctx, mapping = _mapping(route)

    outcome = await _invoke(ctx, mapping, {"title": "Ada", "nope": 1})

    assert _input_error_codes(ctx.executor) == ["invalid_mcp_arguments"]
    assert ctx.executor.requests[0].payload == {}
    assert outcome.is_error is True
    assert "nope" in outcome.structured_content["detail"]["message"]


@pytest.mark.parametrize("error_type", [ValueError, EndpointBindingError])
async def test_mcp_binding_errors_hide_factory_and_validation_secrets(caplog, error_type) -> None:
    route = _path_route()
    factory_secret = f"mcp-factory-secret-{error_type.__name__}-7329"
    cause_secret = f"mcp-factory-cause-{error_type.__name__}-5581"

    def boom() -> str:
        try:
            raise RuntimeError(cause_secret)
        except RuntimeError as exc:
            raise error_type(factory_secret) from exc

    factory_ctx, factory_mapping = _mapping(
        route,
        {"arguments": {"realm": {"hidden": True, "default_factory": boom}}},
    )
    factory_outcome = await _invoke(
        factory_ctx,
        factory_mapping,
        {"item_id": 1, "marker": None},
    )
    validation_secret = "mcp-validation-secret-3194"
    validation_ctx, validation_mapping = _mapping(
        route,
        {
            "arguments": {
                "item_id": {
                    "hidden": True,
                    "default_factory": lambda: validation_secret,
                }
            }
        },
    )
    validation_outcome = await _invoke(
        validation_ctx,
        validation_mapping,
        {"marker": None},
    )

    assert _input_error_codes(factory_ctx.executor) == ["invalid_mcp_arguments"]
    assert _input_error_codes(validation_ctx.executor) == ["invalid_mcp_arguments"]
    assert factory_outcome.is_error is True
    assert validation_outcome.is_error is True
    assert factory_outcome.structured_content["detail"]["code"] == "invalid_mcp_arguments"
    assert validation_outcome.structured_content["detail"]["code"] == "invalid_mcp_arguments"
    assert factory_outcome.structured_content["detail"]["message"] == (
        "Hidden value factory failed for argument 'realm'."
    )
    assert validation_outcome.structured_content["detail"]["message"] == (
        "Invalid hidden value for argument 'item_id'."
    )
    rendered = json.dumps(
        [factory_outcome.structured_content, validation_outcome.structured_content]
    )
    assert factory_secret not in rendered
    assert cause_secret not in rendered
    assert validation_secret not in rendered
    assert factory_secret not in caplog.text
    assert cause_secret not in caplog.text
    assert validation_secret not in caplog.text


async def test_missing_auth_context_rejects_before_hidden_factory_runs() -> None:
    route = _path_route()
    calls: list[str] = []
    ctx, mapping = _mapping(
        route,
        {
            "access": "required",
            "arguments": {
                "realm": {
                    "hidden": True,
                    "default_factory": lambda: calls.append("factory") or "core",
                }
            },
        },
    )

    outcome = await _invoke(ctx, mapping, {"item_id": 1, "marker": None})

    assert outcome.is_error is True
    assert outcome.structured_content["detail"]["code"] == "mcp_auth_context_missing"
    assert calls == []
    assert ctx.executor.requests == []


async def test_native_omission_isolates_nested_defaults_and_author_mutation() -> None:
    route = _mutable_route()
    authored_default = {"nested": ["seed"]}
    ctx, mapping, server, _tool = _server_for(
        route,
        {"arguments": {"state": {"default": authored_default}}},
    )
    ctx.executor.result = ExecutionResult(status=200, data={"nested": ["ok"]})
    authored_default["nested"].append("author-change")

    async with Client(server) as client:
        first = await client.call_tool(mapping.name, {})
        assert first.is_error is False
        ctx.executor.requests[0].payload["state"]["nested"].append("first-change")
        second = await client.call_tool(mapping.name, {})

    assert second.is_error is False
    assert ctx.executor.requests[0].payload["state"] == {"nested": ["seed", "first-change"]}
    assert ctx.executor.requests[1].payload["state"] == {"nested": ["seed"]}
    assert (
        ctx.executor.requests[0].payload["state"] is not ctx.executor.requests[1].payload["state"]
    )
    assert (
        ctx.executor.requests[0].payload["state"]["nested"]
        is not ctx.executor.requests[1].payload["state"]["nested"]
    )


async def test_hidden_factory_binds_once_per_call_with_fresh_values() -> None:
    route = _route()
    calls: list[int] = []

    def factory() -> str:
        calls.append(1)
        return f"realm-{len(calls)}"

    definition = {
        "arguments": {"realm": {"hidden": True, "default_factory": factory}},
        "tool_content": {"encoding": "json"},
    }
    ctx, mapping, server, _tool = _server_for(route, definition)

    async with Client(server) as client:
        first = await client.call_tool(mapping.name, {"title": "Ada"})
        second = await client.call_tool(mapping.name, {"title": "Grace"})

    assert calls == [1, 1]
    assert ctx.executor.requests[0].payload["realm"] == "realm-1"
    assert ctx.executor.requests[1].payload["realm"] == "realm-2"
    assert first.is_error is False and second.is_error is False
    assert json.loads(first.content[0].text) == {"ok": True}


async def test_omitted_output_schema_infers_and_explicit_null_disables() -> None:
    route = _route()

    inferred_ctx, inferred_mapping, _server, inferred_tool = _server_for(route)
    assert inferred_ctx is not None
    assert isinstance(inferred_tool.output_schema, dict)
    assert inferred_mapping.description == "Create a task item."

    null_ctx, _mapping_obj, _server2, null_tool = _server_for(
        route,
        {"output_schema": None},
    )
    assert null_ctx is not None
    assert null_tool.output_schema is None


async def test_string_selection_registers_one_inherited_tool() -> None:
    route = _route()
    executor = _Executor()
    ctx = SimpleNamespace(routes=(route,), executor=executor)
    resolved = resolve_endpoint_definitions(
        ctx,
        "DictionaryTools.create",
        interface="mcp",
        surface_name="test",
        extension_fields=MCP_EXTENSION_FIELDS,
    )
    (mapping,) = map_endpoint_definitions(resolved, ctx, server="test", surface_name="test")
    server = FastMCP("dictionary-tools")
    native_tool = register_tool(server, ctx, mapping)

    assert mapping.name == "dictionarytools_create"
    assert native_tool.description == "Create a task item."
    assert sorted(native_tool.parameters["properties"]) == ["dedupe", "realm", "title"]

    async with Client(server) as client:
        result = await client.call_tool(mapping.name, {"title": "Ada"})

    assert result.is_error is False
    assert ctx.executor.requests[0].payload["realm"] == "core"


async def test_flat_annotations_override_method_defaults() -> None:
    route = _route()
    _ctx1, _mapping_obj, _server, native_tool = _server_for(
        route,
        {"annotations": {"readOnlyHint": True, "idempotentHint": True}},
    )

    assert native_tool.annotations.read_only_hint is True
    assert native_tool.annotations.idempotent_hint is True


async def test_removed_native_options_wrapper_and_retired_aliases_reject() -> None:
    route = _route()

    # Retired keys are rejected at the shared SDK boundary on the public
    # builder path; the compiler guidance for direct calls lives in the
    # mapping check file.
    with pytest.raises(TypeError, match="unknown option 'native_options'"):
        _mapping(route, {"native_options": {"title": "Wrapped"}})
    with pytest.raises(TypeError, match="unknown option 'metadata'"):
        _mapping(route, {"metadata": {}})
    for retired in ("transform_args", "exclude_args"):
        with pytest.raises(TypeError, match=f"unknown option {retired!r}"):
            _mapping(route, {retired: {}})


async def test_removed_nested_adapters_grammar_rejects_with_correction() -> None:
    route = _route()

    # Retired grammar is rejected at the shared SDK boundary on the public
    # builder path; the compiler guidance for direct calls lives in the
    # mapping check file.
    with pytest.raises(TypeError, match="unknown option 'adapters'"):
        _mapping(route, {"adapters": {"mcp": {"roles": {"tool": {}}}}})


async def test_resolved_metadata_and_native_keywords_drive_registration() -> None:
    route = _route()
    definition = {
        "name": "tasks.create",
        "tags": ["tasks"],
        "title": "Task creator",
        "version": "3",
    }
    _ctx1, mapping, server, native_tool = _server_for(route, definition)

    assert mapping.name == "tasks_create"
    assert native_tool.name == "tasks_create"
    assert native_tool.title == "Task creator"
    assert native_tool.version == "3"
    assert "tasks" in native_tool.tags
    assert native_tool.description == "Create a task item."


async def test_disabled_tool_keeps_registered_component_with_hidden_visibility() -> None:
    route = _route()
    _ctx1, mapping, _server, native_tool = _server_for(route, {"enabled": False})

    assert mapping.enabled is False
    visibility = native_tool.meta["fastmcp"]["_internal"]["visibility"]
    assert visibility is False


async def test_tool_content_override_controls_rendered_encoding() -> None:
    route = _route()
    definition = {"tool_content": {"encoding": "json"}}
    _ctx1, mapping, server, _tool = _server_for(route, definition)

    async with Client(server) as client:
        result = await client.call_tool(mapping.name, {"title": "Ada"})

    assert json.loads(result.content[0].text) == {"ok": True}


async def test_snapshot_store_wraps_output_schema_as_snapshot_capable() -> None:
    route = _route()
    ctx, mapping = _mapping(route)
    server = FastMCP("dictionary-tools")
    native_tool = register_tool(
        server,
        ctx,
        mapping,
        store=ToolContentSnapshotStore(MCPToolContentPolicy()),
    )

    schema = native_tool.output_schema
    assert schema is not None
    assert schema.get("x-stackemic-snapshot-envelope") is True
    assert "anyOf" in schema


def _documented_route():
    class DictionaryDocumentedTools(Stack(BaseModel)):
        __tablename__ = "dictionary_documented_tools_items"
        title: Mapped[str] = mapped_column(String(200), doc="Short title identifying the task.")

        @POST("create")
        def create(self, title: str, dedupe: bool = False) -> dict[str, Any]:
            """Create a task item.

            Args:
                dedupe: Collapse duplicate submissions.
            """
            return {"title": title, "dedupe": dedupe}

    return next(
        route
        for route in DictionaryDocumentedTools.get_config().routes
        if route.method_name == "create"
    )


def _annotated_route():
    class DictionaryAnnotatedTools(Stack(BaseModel)):
        __tablename__ = "dictionary_annotated_tools_items"
        title: Mapped[str]

        @POST("inspect")
        def inspect(
            self,
            item_id: Annotated[int, Field(description="Item number", ge=1)],
            realm: str = "core",
        ) -> dict[str, Any]:
            """Inspect one item.

            Args:
                realm: Hidden scope selector.
            """
            return {}

    return next(
        route
        for route in DictionaryAnnotatedTools.get_config().routes
        if route.method_name == "inspect"
    )


async def test_inherited_argument_documentation_publishes_in_native_tool_schema() -> None:
    route = _documented_route()
    ctx, mapping, server, native_tool = _server_for(route, None)

    properties = native_tool.parameters["properties"]
    assert properties["title"]["description"] == "Short title identifying the task."
    assert properties["dedupe"]["description"] == "Collapse duplicate submissions."

    async with Client(server) as client:
        result = await client.call_tool(mapping.name, {"title": "Ada", "dedupe": True})

    assert not result.is_error
    (request,) = ctx.executor.requests
    assert request.payload == {"title": "Ada", "dedupe": True}


async def test_projected_description_override_publishes_under_public_alias() -> None:
    route = _documented_route()
    definition = {
        "arguments": {
            "title": {"name": "task_title", "description": "New public wording."},
        }
    }
    ctx, mapping, server, native_tool = _server_for(route, definition)

    properties = native_tool.parameters["properties"]
    assert properties["task_title"]["description"] == "New public wording."
    assert properties["dedupe"]["description"] == "Collapse duplicate submissions."

    async with Client(server) as client:
        result = await client.call_tool(mapping.name, {"task_title": "Ada"})

    assert not result.is_error
    (request,) = ctx.executor.requests
    assert request.payload == {"title": "Ada", "dedupe": False}


@pytest.mark.parametrize("suppressed", [None, ""])
async def test_explicit_suppression_strips_inherited_annotation_descriptions(
    suppressed: str | None,
) -> None:
    route = _annotated_route()
    _inherited_ctx, _inherited_mapping, _inherited_server, inherited_tool = _server_for(route, None)
    inherited_properties = inherited_tool.parameters["properties"]
    assert inherited_properties["item_id"]["description"] == "Item number"
    assert inherited_properties["realm"]["description"] == "Hidden scope selector."

    suppressed_ctx, suppressed_mapping, suppressed_server, suppressed_tool = _server_for(
        route,
        {
            "arguments": {
                "item_id": {"description": suppressed},
                "realm": {"hidden": True},
            }
        },
    )

    item_schema = suppressed_tool.parameters["properties"]["item_id"]
    assert "description" not in item_schema
    assert item_schema["minimum"] == 1
    assert "realm" not in suppressed_tool.parameters["properties"]

    async with Client(suppressed_server) as client:
        result = await client.call_tool(suppressed_mapping.name, {"item_id": 7})

    assert not result.is_error
    (request,) = suppressed_ctx.executor.requests
    assert request.payload == {"item_id": 7, "realm": "core"}
