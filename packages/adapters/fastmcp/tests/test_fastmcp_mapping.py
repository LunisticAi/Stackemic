from __future__ import annotations

from types import SimpleNamespace
from typing import Literal

import pytest
from stackemic import GET, BaseModel, Stack
from stackemic.adapters.fastmcp.projection import (
    MCPRouteMapping,
    annotations_for_route,
    map_endpoint_definition,
    map_endpoint_definitions,
    mcp_name_for_route,
)
from stackemic.adapters.fastmcp.projection.options import MCP_EXTENSION_FIELDS
from stackemic.adapters.sdk import (
    ResolvedEndpointDefinition,
    resolve_endpoint_definitions,
)
from stackemic.schema import Mapped


def _route_spec(
    *,
    owner: str = "User Profile",
    method_name: str = "Get Report",
    http_method: str = "GET",
    path: str = "/users/{id}",
    route_id: str = "route-1",
    stream: bool = False,
    doc: dict | None = None,
    parameters: dict | None = None,
    owner_model_id: str | None = None,
):
    return SimpleNamespace(
        id=route_id,
        owner=owner,
        method_name=method_name,
        http_method=http_method,
        path=path,
        options=SimpleNamespace(stream=stream),
        doc=doc or {},
        owner_model_id=owner_model_id,
        type_info=SimpleNamespace(parameters=parameters or {}),
    )


def _ctx(*routes):
    return SimpleNamespace(routes=routes)


def _resolved(route, definition=None):
    return ResolvedEndpointDefinition(route=route, definition=definition or {})


def _map_one(route, definition=None, *, access="inherit", server="default"):
    """Expand one resolved definition and return its single default mapping."""

    return map_endpoint_definition(
        _resolved(route, definition),
        _ctx(route),
        server=server,
        access=access,
        surface_name="test",
    )[0]


def _map_all(routes, endpoints=None, *, access="inherit"):
    """Resolve a selection and expand every role mapping."""

    ctx = _ctx(*routes)
    resolved = resolve_endpoint_definitions(
        ctx,
        endpoints,
        interface="mcp",
        surface_name="test",
        extension_fields=MCP_EXTENSION_FIELDS,
    )
    return map_endpoint_definitions(
        resolved, ctx, server="default", access=access, surface_name="test"
    )


def test_mcp_name_normalization() -> None:
    route = _route_spec()

    assert mcp_name_for_route(route) == "user_profile_get_report"


def test_mcp_name_accepts_explicit_route_metadata() -> None:
    route = _route_spec()

    assert mcp_name_for_route(route, "memory.search") == "memory_search"


@pytest.mark.parametrize(
    "name",
    (
        "",
        "Memory.Search",
        ".memory.search",
        "memory..search",
        "memory search",
        "memory/search",
    ),
)
def test_mcp_name_rejects_invalid_explicit_metadata(name: str) -> None:
    route = _route_spec()

    with pytest.raises(ValueError, match="MCP name"):
        mcp_name_for_route(route, name)


def test_default_all_selection_expands_one_graph_documented_tool() -> None:
    route = _route_spec(
        http_method="POST",
        path="/runs",
        doc={"summary": "Run it", "description": "Longer body", "tags": ["runs"]},
    )

    mappings = _map_all([route])

    assert len(mappings) == 1
    mapping = mappings[0]
    assert isinstance(mapping, MCPRouteMapping)
    assert mapping.kind == "tool"
    assert mapping.name == "user_profile_get_report"
    assert mapping.uri is None
    assert mapping.description == "Run it\n\nLonger body"
    assert mapping.tags == ("runs",)
    assert mapping.definition is not None
    assert mapping.role_options is not None
    assert mapping.role_options.role == "tool"


def test_summary_falls_back_when_description_absent() -> None:
    route = _route_spec(http_method="POST", doc={"summary": "Summarized prompt"})
    prompt = _map_one(route, {"prompt": True})

    assert prompt.kind == "prompt"
    assert prompt.description == "Summarized prompt"


def test_summary_and_description_render_with_blank_line() -> None:
    route = _route_spec(doc={"summary": "Sum", "description": "Body"})

    assert _map_one(route).description == "Sum\n\nBody"


def test_explicit_empty_description_clears_the_inherited_field() -> None:
    route = _route_spec(doc={"summary": "Sum", "description": "Body"})

    assert _map_one(route, {"description": ""}).description == "Sum"


def test_endpoint_name_override_sets_component_name() -> None:
    route = _route_spec()

    assert _map_one(route, {"name": "tasks.list"}).name == "tasks_list"


def test_omitted_mcp_options_default_to_one_tool() -> None:
    route = _route_spec()

    mapping = _map_one(route, {})

    assert mapping.kind == "tool"


def test_resource_uri_selects_one_resource_or_template_and_keeps_argument_overrides() -> None:
    route = _route_spec(http_method="GET", path="/users/{id}", parameters={"id": str})

    mapping = _map_one(
        route,
        {"resource": "users://{alias}", "arguments": {"id": {"name": "alias"}}},
    )

    assert mapping.kind == "resource_template"
    assert mapping.uri == "users://{alias}"
    assert mapping.arguments[0].public_name == "alias"


def test_resource_and_prompt_can_retain_active_tool_without_nested_roles() -> None:
    route = _route_spec(http_method="GET", path="/users/{id}", parameters={"id": str})
    mappings = _map_all(
        [route],
        {"route-1": {"resource": "users://{id}", "prompt": True, "tool": True}},
    )
    assert [mapping.kind for mapping in mappings] == ["tool", "resource_template", "prompt"]


def test_retired_mcp_role_fields_fail_closed() -> None:
    route = _route_spec(http_method="GET", path="/users/{id}", parameters={"id": str})
    for field, value in (
        ("role", "tool"),
        ("roles", {"tool": {}, "prompt": {}}),
        ("uri", "users://one"),
        ("uri_template", "users://{id}"),
    ):
        with pytest.raises((TypeError, ValueError), match=field):
            _map_one(route, {field: value})


@pytest.mark.parametrize("resource", ["users://{id!r}", "users://{id:02d}"])
def test_resource_uri_rejects_non_simple_placeholder_syntax(resource: str) -> None:
    route = _route_spec(http_method="GET", path="/users/{id}", parameters={"id": str})

    with pytest.raises(ValueError, match="simple argument names"):
        _map_one(route, {"resource": resource})


def test_resource_uri_selects_template_without_role_declaration() -> None:
    route = _route_spec(http_method="GET", path="/users/{id}", parameters={"id": str})

    mapping = _map_one(route, {"resource": "users://{id}"})

    assert mapping.kind == "resource_template"
    assert mapping.uri == "users://{id}"
    assert mapping.role_options is not None
    assert mapping.role_options.common_fields == {}


def test_roles_expand_in_fixed_order() -> None:
    route = _route_spec(http_method="GET", path="/users/{id}", parameters={"id": str})
    definition = {
        "prompt": {"name": "greet.prompt"},
        "resource": "users://{id}",
        "tool": {"name": "greet.tool"},
    }

    mappings = map_endpoint_definition(
        _resolved(route, definition),
        _ctx(route),
        server="default",
        surface_name="test",
    )

    assert [mapping.kind for mapping in mappings] == [
        "tool",
        "resource_template",
        "prompt",
    ]
    assert [mapping.name for mapping in mappings] == [
        "greet_tool",
        "user_profile_get_report",
        "greet_prompt",
    ]


def test_role_tags_append_to_inherited_tags() -> None:
    route = _route_spec(doc={"tags": ["users"]})

    tool, _prompt = _map_all(
        [route],
        {
            "route-1": {
                "tags": ["admin"],
                "tool": {"tags": ["ops"]},
                "prompt": True,
            }
        },
    )

    assert tool.tags == ("users", "admin", "ops")


def test_builder_access_required_sets_auth_and_policy_overrides() -> None:
    mapping = _map_one(_route_spec(), access="required")

    assert mapping.auth == "required"
    assert mapping.policy_overrides == {"auth": {"enabled": True, "required": True}}


def test_endpoint_access_public_overrides_route_policy() -> None:
    mapping = _map_one(_route_spec(), {"access": "public"})

    assert mapping.auth == "public"
    assert mapping.policy_overrides == {"auth": {"enabled": False, "required": False}}


def test_disabled_role_keeps_mapping_with_effective_enabled_state() -> None:
    route = _route_spec()

    endpoint_disabled = _map_one(route, {"enabled": False})
    tool, prompt = _map_all(
        [route],
        {
            "route-1": {
                "tool": {"enabled": False},
                "prompt": True,
            }
        },
    )

    assert endpoint_disabled.enabled is False
    assert tool.enabled is False
    assert prompt.enabled is True
    assert endpoint_disabled.name == tool.name == prompt.name == "user_profile_get_report"


def test_resource_requires_a_nonempty_uri() -> None:
    route = _route_spec(http_method="GET", path="/users")
    for uri in (None, "", 3, {}):
        with pytest.raises(TypeError, match="resource must be a non-empty URI"):
            _map_one(route, {"resource": uri})


def test_resource_placeholder_without_matching_argument_is_rejected() -> None:
    route = _route_spec(http_method="GET", path="/users")
    with pytest.raises(ValueError, match="not an exposed public argument"):
        _map_one(route, {"resource": "users://{id}"})


def test_resource_template_placeholders_must_reference_public_arguments() -> None:
    route = _route_spec(http_method="GET", path="/users")

    with pytest.raises(ValueError, match="not an exposed public argument"):
        _map_one(
            route,
            {"resource": "users://{user_id}"},
        )


def test_resource_template_placeholders_cannot_reference_hidden_arguments() -> None:
    route = _route_spec(http_method="GET", path="/users/{id}", parameters={"id": str})
    definition = {
        "resource": "users://{id}",
        "arguments": {"id": {"hidden": True, "default": "u1"}},
    }

    with pytest.raises(ValueError, match="hidden"):
        _map_one(route, definition)


def test_fixed_resource_uri_must_not_omit_required_exposed_arguments() -> None:
    route = _route_spec(http_method="GET", path="/users/{id}", parameters={"id": str})

    with pytest.raises(ValueError, match="must not require exposed arguments"):
        _map_one(
            route,
            {"resource": "users://static"},
        )


def test_plain_resource_rejects_required_exposed_arguments() -> None:
    route = _route_spec(http_method="GET", path="/users/{id}", parameters={"id": str})

    with pytest.raises(ValueError, match="must not require exposed arguments"):
        _map_one(route, {"resource": "users://static"})


def test_streaming_route_is_rejected_for_resource_roles_only() -> None:
    streamed = _route_spec(http_method="GET", stream=True)

    with pytest.raises(ValueError, match="streaming"):
        _map_one(streamed, {"resource": "v://x"})

    tool = _map_one(streamed)

    assert tool.kind == "tool"


def test_resource_uri_template_with_optional_arguments_keeps_defaults() -> None:
    route = _route_spec(
        http_method="GET",
        path="/users/{id}",
        parameters={"id": str, "verbose": "bool"},
    )
    definition = {
        "resource": "users://{id}",
        "arguments": {"verbose": {"default": False}},
    }

    mapping = _map_one(route, definition)

    assert mapping.kind == "resource_template"
    assert mapping.uri == "users://{id}"


def test_mime_type_is_supported_only_for_resource_roles() -> None:
    plain = _route_spec(http_method="GET", path="/users")
    resource = _map_one(
        plain,
        {"resource": "users://all", "mime_type": "text/markdown"},
    )

    assert resource.mime_type == "text/markdown"

    with pytest.raises(ValueError, match="mime_type"):
        _map_one(plain, {"mime_type": "text/plain"})


def test_tool_content_is_supported_only_for_the_tool_role() -> None:
    plain = _route_spec(http_method="POST", path="/runs")

    with pytest.raises(ValueError, match="tool_content"):
        _map_one(plain, {"prompt": True, "tool_content": {"encoding": "json"}})


def test_tool_content_overrides_are_immutable_and_isolated() -> None:
    overrides = {
        "encoding": "toon",
        "threshold_bytes": 1024,
        "object_page_size": 8,
    }
    definition = {"tool_content": overrides}
    mapping = _map_one(_route_spec(http_method="POST", path="/runs"), definition)
    overrides["encoding"] = "json"

    assert mapping.tool_content == {
        "encoding": "toon",
        "threshold_bytes": 1024,
        "object_page_size": 8,
    }
    with pytest.raises(TypeError):
        mapping.tool_content["encoding"] = "json"


def test_removed_uri_field_points_to_resource_choice() -> None:
    with pytest.raises(TypeError, match="use 'resource'"):
        _map_one(_route_spec(), {"uri": "v://x"})


def test_retired_transform_exclusion_and_metadata_fields_are_rejected() -> None:
    route = _route_spec()

    with pytest.raises(TypeError, match="use 'meta'"):
        _map_one(route, {"metadata": {}})
    for field in ("transform_args", "exclude_args"):
        with pytest.raises(TypeError, match="hide arguments"):
            _map_one(route, {field: {}})


def test_removed_native_options_wrapper_rejects_with_direct_correction() -> None:
    route = _route_spec()

    with pytest.raises(TypeError, match="cannot use 'native_options'"):
        _map_one(route, {"native_options": {"title": "Wrapped"}})


def test_removed_nested_adapters_grammar_rejects_with_direct_correction() -> None:
    route = _route_spec()

    with pytest.raises(TypeError, match="cannot use 'adapters'"):
        _map_one(route, {"adapters": {"mcp": {"roles": {"tool": {}}}}})


def test_native_data_shapes_are_validated_inside_fastmcp() -> None:
    route = _route_spec()

    with pytest.raises(TypeError, match="icons"):
        _map_one(route, {"icons": "bad"})
    with pytest.raises(TypeError, match="annotations"):
        _map_one(route, {"annotations": "bad"})

    shaped = _map_one(
        route,
        {
            "title": "Report",
            "version": "2",
            "icons": [{"src": "https://example.com/x.png"}],
            "annotations": {"readOnlyHint": True},
            "meta": {"trace": "abc"},
        },
    )

    assert shaped.title == "Report"
    assert shaped.version == "2"
    assert shaped.icons == ({"src": "https://example.com/x.png"},)
    assert shaped.annotations["readOnlyHint"] is True
    assert shaped.meta == {"trace": "abc"}


def test_component_option_shapes_reject_invalid_values() -> None:
    route = _route_spec()
    for definition in ({"prompt": False}, {"tool": False}, {"resource": {}}, {"resource": 3}):
        with pytest.raises(TypeError):
            _map_one(route, definition)
    with pytest.raises(TypeError, match="unknown option"):
        _map_one(route, {"prompt": {"kind": "tool"}})
    with pytest.raises(ValueError, match="already a tool"):
        _map_one(route, {"tool": True})


def test_unknown_flat_options_are_rejected() -> None:
    with pytest.raises(TypeError, match="unknown MCP option"):
        _map_one(_route_spec(), {"bogus": 1})


def test_explicit_mcp_name_participates_in_collision_detection() -> None:
    route_one = _route_spec(owner="MemoryIngestion", method_name="write_facts", route_id="route-a")
    route_two = _route_spec(owner="LegacyMemory", method_name="write_facts", route_id="route-b")
    endpoints = {
        "route-a": {"name": "memory.write_facts"},
        "route-b": {"name": "memory.write_facts"},
    }

    with pytest.raises(ValueError, match="Duplicate MCP tool identity"):
        _map_all([route_one, route_two], endpoints)


def test_names_that_become_equal_after_the_dot_change_collide() -> None:
    route_one = _route_spec(owner="A", method_name="one", route_id="route-a")
    route_two = _route_spec(owner="B", method_name="two", route_id="route-b")
    endpoints = {
        "route-a": {"name": "a.b_c"},
        "route-b": {"name": "a_b.c"},
    }

    with pytest.raises(ValueError, match="Duplicate MCP tool identity 'a_b_c'"):
        _map_all([route_one, route_two], endpoints)


def test_default_name_that_equals_an_explicit_name_collides() -> None:
    route_one = _route_spec(owner="Memory", method_name="search", route_id="route-a")
    route_two = _route_spec(owner="Other", method_name="find", route_id="route-b")
    endpoints = {"route-a": {}, "route-b": {"name": "memory.search"}}

    with pytest.raises(ValueError, match="Duplicate MCP tool identity 'memory_search'"):
        _map_all([route_one, route_two], endpoints)


def test_same_tool_name_with_different_versions_is_rejected() -> None:
    route_one = _route_spec(route_id="route-a")
    route_two = _route_spec(route_id="route-b")
    endpoints = {
        "route-a": {"name": "memory.search", "version": "1"},
        "route-b": {"name": "memory.search", "version": "2"},
    }

    with pytest.raises(ValueError, match="Duplicate MCP tool identity"):
        _map_all([route_one, route_two], endpoints)


def test_same_resource_uri_with_different_versions_is_rejected() -> None:
    route_one = _route_spec(route_id="route-a", path="/users", parameters={})
    route_two = _route_spec(route_id="route-b", path="/users", parameters={})
    endpoints = {
        "route-a": {"resource": "users://items", "version": "1"},
        "route-b": {"resource": "users://items", "version": "2"},
    }

    with pytest.raises(ValueError, match="Duplicate MCP resource identity"):
        _map_all([route_one, route_two], endpoints)


def test_mcp_annotations_default_by_method() -> None:
    assert annotations_for_route(_route_spec(http_method="GET")) == {"readOnlyHint": True}
    assert annotations_for_route(_route_spec(http_method="POST")) == {
        "idempotentHint": False,
    }
    assert annotations_for_route(_route_spec(http_method="PUT")) == {
        "destructiveHint": True,
        "idempotentHint": False,
    }


def test_post_annotations_leave_destructive_hint_to_protocol_default() -> None:
    route = _route_spec(http_method="POST")

    assert "destructiveHint" not in annotations_for_route(route)
    assert annotations_for_route(route, {"destructiveHint": False})["destructiveHint"] is False


def test_mcp_annotations_accept_explicit_metadata() -> None:
    route = _route_spec(http_method="POST")

    assert annotations_for_route(route, {"readOnlyHint": True})["readOnlyHint"] is True


def test_mapping_arguments_preserve_live_nullable_annotations_and_defaults() -> None:
    class ObservableItem(Stack(BaseModel)):
        __tablename__ = "fastmcp_optional_filter_items"

        component: Mapped[str]

        @GET("recent")
        def recent(self, component: str | None = None) -> list[str]:
            return [component] if component is not None else []

    route = next(
        route for route in ObservableItem.get_config().routes if route.method_name == "recent"
    )
    mapping = _map_one(route)

    (argument,) = mapping.arguments
    assert argument.name == "component"
    assert argument.public_name == "component"
    assert argument.annotation == str | None
    assert argument.default is None
    assert argument.required is False


def test_mapping_arguments_apply_model_enum_constraints() -> None:
    route = _route_spec(
        http_method="GET",
        path="/tasks",
        parameters={"status": "str"},
        route_id="route-enum",
        owner_model_id="model-1",
    )
    ctx = SimpleNamespace(
        routes=(route,),
        config=SimpleNamespace(
            models={"model-1": SimpleNamespace(enums={"status": ["open", "done"]})}
        ),
    )

    mapping = map_endpoint_definition(_resolved(route), ctx, server="default", surface_name="test")[
        0
    ]

    assert mapping.arguments[0].annotation == Literal["open", "done"]


def test_mapping_arguments_apply_public_aliases_and_field_merging() -> None:
    route = _route_spec(http_method="POST", path="/users", parameters={"user_name": str})
    definition = {
        "arguments": {"user_name": {"description": "Who"}},
        "tool": {"arguments": {"user_name": {"name": "person"}}},
        "prompt": True,
    }

    mapping = _map_one(route, definition)

    (argument,) = mapping.arguments
    assert argument.name == "user_name"
    assert argument.public_name == "person"
    assert argument.description == "Who"

    with pytest.raises(ValueError, match="unknown argument"):
        _map_one(route, {"arguments": {"nope": {}}})


def test_vector_descriptions_and_tags_are_derived_fallbacks_only() -> None:
    route = _route_spec(owner="Vec", method_name="search", doc={})
    ctx = SimpleNamespace(
        routes=(route,),
        vectors=(
            {
                "model_name": "Vec",
                "table_name": "vec_items",
                "provider": "pgvector",
                "indexes": ("ivf",),
                "readiness": "ready",
            },
        ),
    )

    derived = map_endpoint_definition(_resolved(route), ctx, server="default", surface_name="test")[
        0
    ]
    authored = map_endpoint_definition(
        _resolved(route, {"description": "Authored."}),
        ctx,
        server="default",
        surface_name="test",
    )[0]

    assert derived.description == "Search the vec_items vector index."
    assert "vector" in derived.tags
    assert "vector-search" in derived.tags
    assert derived.vector_metadata is not None
    assert authored.description == "Authored."
