"""Native resource/template/prompt registration over the resolved contract.

Covers role composition, explicit URI aliases, inherited documentation,
disabled-role visibility, protected bindings, and native collision refusal
through a native in-process FastMCP client.
"""

from __future__ import annotations

import json
import traceback
from types import SimpleNamespace
from typing import Annotated, Any

import pytest
from fastmcp import Client, FastMCP
from mcp.shared.exceptions import MCPError
from pydantic import Field
from stackemic import GET, BaseModel, Stack
from stackemic.adapters.fastmcp.projection import map_endpoint_definitions
from stackemic.adapters.fastmcp.projection.options import MCP_EXTENSION_FIELDS
from stackemic.adapters.fastmcp.runtime.resources import _invoke
from stackemic.adapters.sdk import resolve_endpoint_definitions
from stackemic.runtime.serve.execution.response import ExecutionResult
from stackemic.schema import Mapped, String, mapped_column

from packages.adapters.fastmcp.tests._registration import (
    register_prompt,
    register_resource,
    register_tool,
)
from packages.adapters.fastmcp.tests._registration import (
    register_resource_template as register_template,
)


class _Executor:
    def __init__(self, data: Any) -> None:
        self.data = data
        self.requests: list[Any] = []

    async def execute(self, request: Any) -> ExecutionResult:
        self.requests.append(request)
        return ExecutionResult(status=200, data=self.data)


def _stack():
    class DictionaryRoles(Stack(BaseModel)):
        __tablename__ = "dictionary_roles_items"
        title: Mapped[str]

        @GET("list")
        def list_items(self, verbose: bool = False) -> dict[str, Any]:
            """List dictionary role items."""
            return {"items": [self.title]}

        @GET("{task_id}")
        def get_item(self, task_id: str, realm: str = "core") -> dict[str, Any]:
            """Get one dictionary role item."""
            return {"task_id": task_id, "realm": realm}

    return DictionaryRoles


def _route(method_name: str):
    stack = _stack()
    return next(route for route in stack.get_config().routes if route.method_name == method_name)


def _mappings(route, definition, *, data: Any = "role-ok"):
    ctx = SimpleNamespace(routes=(route,), executor=_Executor(data))
    resolved = resolve_endpoint_definitions(
        ctx,
        {str(route.id): definition},
        interface="mcp",
        surface_name="test",
        extension_fields=MCP_EXTENSION_FIELDS,
    )
    mappings = map_endpoint_definitions(resolved, ctx, server="test", surface_name="test")
    return ctx, mappings


def _register(server, ctx, mapping):
    if mapping.kind == "tool":
        return register_tool(server, ctx, mapping)
    if mapping.kind == "resource":
        return register_resource(server, ctx, mapping)
    if mapping.kind == "resource_template":
        return register_template(server, ctx, mapping)
    return register_prompt(server, ctx, mapping)


def _registered_on(server, ctx, mappings):
    for mapping in mappings:
        _register(server, ctx, mapping)
    return server


def _component_meta(server, *, uri: str | None = None, name: str | None = None) -> dict:
    components = server._local_provider._components
    for key, component in components.items():
        component_uri = str(getattr(component, "uri", getattr(component, "uri_template", "")) or "")
        if uri is not None and component_uri == uri:
            return component.meta
        if name is not None and str(getattr(component, "name", "")) == name:
            return component.meta
    raise AssertionError("component not found")


def _visibility(meta: dict | None) -> Any:
    assert meta is not None
    return meta["fastmcp"]["_internal"]["visibility"]


async def test_plain_resource_reads_with_explicit_uri_and_inherited_defaults() -> None:
    route = _route("list_items")
    definition = {"resource": "stackemic://dictionary-roles/items"}
    ctx, mappings = _mappings(route, definition, data={"items": ["Ada"]})
    server = _registered_on(FastMCP("roles"), ctx, mappings)
    mapping = mappings[0]

    assert mapping.description == "List dictionary role items."

    async with Client(server) as client:
        contents = await client.read_resource("stackemic://dictionary-roles/items")

    (request,) = ctx.executor.requests
    assert request.payload == {"verbose": False}
    assert json.loads(contents[0].text) == {"items": ["Ada"]}


async def test_resource_template_maps_placeholders_through_public_aliases() -> None:
    route = _route("get_item")
    definition = {
        "arguments": {"task_id": {"name": "item"}},
        "resource": "stackemic://dictionary-roles/items/{item}",
        "mime_type": "application/json",
    }
    ctx, mappings = _mappings(route, definition, data={"task_id": "3"})
    server = _registered_on(FastMCP("roles"), ctx, mappings)

    async with Client(server) as client:
        contents = await client.read_resource("stackemic://dictionary-roles/items/3")

    (request,) = ctx.executor.requests
    assert request.payload == {"task_id": "3", "realm": "core"}
    assert json.loads(contents[0].text) == {"task_id": "3"}


async def test_resource_template_placeholder_still_requires_an_actual_uri_value() -> None:
    route = _route("get_item")
    definition = {
        "arguments": {"task_id": {"default": "fallback"}},
        "resource": "stackemic://dictionary-roles/items/{task_id}",
    }
    ctx, mappings = _mappings(route, definition, data={"task_id": "fallback"})
    server = _registered_on(FastMCP("roles"), ctx, mappings)

    async with Client(server) as client:
        with pytest.raises(MCPError):
            await client.read_resource("stackemic://dictionary-roles/items/")

    assert ctx.executor.requests == []


async def test_prompt_uses_public_aliases_and_inherited_documentation() -> None:
    route = _route("get_item")
    definition = {
        "arguments": {"task_id": {"name": "task"}},
        "prompt": True,
        "name": "review.item",
    }
    ctx, mappings = _mappings(route, definition, data="Review the item now.")
    server = _registered_on(FastMCP("roles"), ctx, mappings)
    mapping = mappings[0]

    assert mapping.name == "review_item"

    async with Client(server) as client:
        outcome = await client.get_prompt("review_item", {"task": "3"})

    (request,) = ctx.executor.requests
    assert request.payload == {"task_id": "3", "realm": "core"}
    assert outcome.messages


async def test_disabled_roles_keep_registered_components_hidden() -> None:
    route = _route("list_items")
    definition = {
        "enabled": False,
        "resource": "stackemic://dictionary-roles/items",
    }
    ctx, mappings = _mappings(route, definition)
    server = _registered_on(FastMCP("roles"), ctx, mappings)

    assert mappings[0].enabled is False
    assert _visibility(_component_meta(server, uri="stackemic://dictionary-roles/items")) is False


async def test_disabled_prompts_keep_registered_components_hidden() -> None:
    route = _route("get_item")
    definition = {"prompt": True, "name": "review.item", "enabled": False}
    ctx, mappings = _mappings(route, definition)
    server = _registered_on(FastMCP("roles"), ctx, mappings)

    assert _visibility(_component_meta(server, name="review_item")) is False


async def test_tool_and_prompt_roles_compose_from_one_definition() -> None:
    route = _route("get_item")
    definition = {"tool": True, "prompt": {"name": "review.item"}}
    ctx, mappings = _mappings(route, definition, data="composed")
    server = FastMCP("roles")
    for mapping in mappings:
        _register(server, ctx, mapping)

    assert [mapping.kind for mapping in mappings] == ["tool", "prompt"]

    async with Client(server) as client:
        tool_result = await client.call_tool(mapping_name(mappings), {"task_id": "3"})
        prompt_result = await client.get_prompt("review_item", {"task_id": "3"})

    assert len(ctx.executor.requests) == 2
    assert tool_result.is_error is False
    assert prompt_result.messages


def mapping_name(mappings):
    return mappings[0].name


async def test_multi_role_common_fields_are_defaults_and_role_fields_override() -> None:
    route = _route("get_item")
    definition = {
        "name": "tasks.fetch",
        "description": "Shared documentation.",
        "arguments": {"task_id": {"description": "Which item"}},
        "tool": {"name": "tasks.fetch.tool"},
        "prompt": {
            "name": "tasks.fetch.prompt",
            "arguments": {"task_id": {"name": "task"}},
        },
    }
    ctx, mappings = _mappings(route, definition, data="composed")

    assert [mapping.kind for mapping in mappings] == ["tool", "prompt"]
    tool, prompt = mappings
    assert tool.name == "tasks_fetch_tool"
    assert prompt.name == "tasks_fetch_prompt"
    assert tool.description == "Get one dictionary role item.\n\nShared documentation."
    assert prompt.description == tool.description
    assert tool.arguments[0].public_name == "task_id"
    assert tool.arguments[0].description == "Which item"
    assert prompt.arguments[0].public_name == "task"
    assert prompt.arguments[0].description == "Which item"


async def test_removed_role_grammar_is_rejected_before_publication() -> None:
    route = _route("list_items")
    for definition in (
        {"role": "tool"},
        {"roles": {"tool": {}, "prompt": {}}},
        {"uri": "stackemic://x"},
        {"uri_template": "stackemic://x/{task_id}"},
    ):
        with pytest.raises(TypeError, match="unknown option"):
            _mappings(route, definition)


async def test_resource_binding_error_hides_factory_secret_and_chain(caplog) -> None:
    route = _route("list_items")
    secret = "resource-factory-secret-5542"

    def boom() -> bool:
        raise RuntimeError(secret)

    definition = {
        "arguments": {"verbose": {"hidden": True, "default_factory": boom}},
        "resource": "stackemic://dictionary-roles/secret-test",
    }
    ctx, mappings = _mappings(route, definition)

    with pytest.raises(MCPError) as excinfo:
        await _invoke(ctx, mappings[0], {})

    rendered = "".join(
        traceback.format_exception(type(excinfo.value), excinfo.value, excinfo.value.__traceback__)
    )
    assert "invalid_mcp_arguments" in rendered
    assert "Hidden value factory failed for argument 'verbose'." in rendered
    assert secret not in rendered
    assert secret not in caplog.text
    assert ctx.executor.requests == []


async def test_resource_missing_auth_context_rejects_before_factory() -> None:
    route = _route("list_items")
    calls: list[str] = []
    definition = {
        "access": "required",
        "arguments": {
            "verbose": {
                "hidden": True,
                "default_factory": lambda: calls.append("factory") or False,
            }
        },
        "resource": "stackemic://dictionary-roles/auth-test",
    }
    ctx, mappings = _mappings(route, definition)

    with pytest.raises(MCPError, match="mcp_auth_context_missing"):
        await _invoke(ctx, mappings[0], {})

    assert calls == []
    assert ctx.executor.requests == []


async def test_unexpected_arguments_reject_before_execution_for_roles() -> None:
    route = _route("get_item")
    definition = {"resource": "tasks://{task_id}"}
    ctx, mappings = _mappings(route, definition)

    with pytest.raises(MCPError, match="invalid_mcp_arguments"):
        await _invoke(ctx, mappings[0], {"task_id": "3", "nope": 1})

    assert ctx.executor.requests == []


async def test_native_collision_refusal_is_preserved_for_resources() -> None:
    route = _route("list_items")
    definition = {"resource": "stackemic://dictionary-roles/items"}
    ctx, mappings = _mappings(route, definition)
    server = FastMCP("roles", on_duplicate="error")
    _register(server, ctx, mappings[0])

    with pytest.raises(Exception):
        _register(server, ctx, mappings[0])


def _documented_route(method_name: str):
    class DictionaryDocumentedRoles(Stack(BaseModel)):
        __tablename__ = "dictionary_documented_roles_items"
        title: Mapped[str] = mapped_column(String(200), doc="Short title identifying the task.")

        @GET("show/{title}")
        def show_item(self, title: str, verbose: bool = False) -> dict[str, Any]:
            """Show one documented item.

            Args:
                verbose: Include audit metadata.
            """
            return {"title": title}

        @GET("inspect/{item_id}")
        def inspect_item(
            self,
            item_id: Annotated[int, Field(description="Item number", ge=1)],
        ) -> dict[str, Any]:
            """Inspect one item."""
            return {"item_id": item_id}

    stack = DictionaryDocumentedRoles
    return next(route for route in stack.get_config().routes if route.method_name == method_name)


async def test_roles_publish_inherited_argument_documentation_natively() -> None:
    route = _documented_route("show_item")
    definition = {
        "tool": {"name": "tasks.show.tool"},
        "resource": "stackemic://documented/{title}",
        "prompt": {"name": "tasks.show.prompt"},
    }
    ctx, mappings = _mappings(route, definition, data={"title": "Ada"})
    server = FastMCP("roles")
    components = {mapping.kind: _register(server, ctx, mapping) for mapping in mappings}

    for kind in ("tool", "resource_template"):
        properties = components[kind].parameters["properties"]
        assert properties["title"]["description"] == "Short title identifying the task.", kind
        assert properties["verbose"]["description"] == "Include audit metadata.", kind

    prompt_component = await server.get_prompt("tasks_show_prompt")
    prompt_arguments = {
        argument.name: argument.description for argument in prompt_component.arguments
    }
    # FastMCP appends its native JSON-schema hint once an argument annotation
    # carries field metadata; the inherited graph text is the published prefix.
    assert prompt_arguments["title"].startswith("Short title identifying the task.")
    assert "Include audit metadata" in prompt_arguments["verbose"]

    async with Client(server) as client:
        tool_result = await client.call_tool("tasks_show_tool", {"title": "Ada", "verbose": True})
        contents = await client.read_resource("stackemic://documented/Ada")

    assert tool_result.is_error is False
    assert [request.payload for request in ctx.executor.requests] == [
        {"title": "Ada", "verbose": True},
        {"title": "Ada", "verbose": False},
    ]
    assert json.loads(contents[0].text) == {"title": "Ada"}


async def test_prompt_invocation_binds_described_arguments_and_publishes_docs() -> None:
    route = _documented_route("show_item")
    definition = {"prompt": True, "name": "tasks.show.prompt"}
    ctx, mappings = _mappings(route, definition, data="Show: Ada")
    server = FastMCP("roles")
    _register(server, ctx, mappings[0])

    prompt_component = await server.get_prompt("tasks_show_prompt")
    prompt_arguments = {
        argument.name: argument.description for argument in prompt_component.arguments
    }
    assert prompt_arguments["title"].startswith("Short title identifying the task.")

    async with Client(server) as client:
        outcome = await client.get_prompt("tasks_show_prompt", {"title": "Ada"})

    (request,) = ctx.executor.requests
    assert request.payload == {"title": "Ada", "verbose": False}
    assert outcome.messages


async def test_role_suppression_strips_inherited_descriptions_without_constraints() -> None:
    route = _documented_route("inspect_item")
    _inherited_ctx, _inherited_mappings = _mappings(
        route,
        {"resource": "stackemic://inherited/{item_id}"},
        data={"item_id": 3},
    )
    inherited_server = FastMCP("roles-inherited")
    inherited_template = None
    for inherited_mapping in _inherited_mappings:
        inherited_template = _register(inherited_server, _inherited_ctx, inherited_mapping)
    inherited_properties = inherited_template.parameters["properties"]
    assert inherited_properties["item_id"]["description"] == "Item number"

    ctx, mappings = _mappings(
        route,
        {
            "resource": "stackemic://documented/{item_id}",
            "arguments": {"item_id": {"description": None}},
        },
        data={"item_id": 3},
    )
    server = FastMCP("roles")
    template = None
    for mapping in mappings:
        template = _register(server, ctx, mapping)

    item_schema = template.parameters["properties"]["item_id"]
    assert "description" not in item_schema
    assert item_schema["minimum"] == 1

    async with Client(server) as client:
        contents = await client.read_resource("stackemic://documented/3")

    (request,) = ctx.executor.requests
    assert request.payload == {"item_id": 3}
    assert json.loads(contents[0].text) == {"item_id": 3}
