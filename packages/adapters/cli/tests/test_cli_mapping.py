from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic.adapters.cli.projection.mapping import (
    CliRouteMapping,
    map_endpoint_definition,
    map_endpoint_definitions,
)
from stackemic.adapters.cli.projection.names import command_tokens_for_route, shell_token
from stackemic.adapters.cli.projection.options import CLI_EXTENSION_FIELDS
from stackemic.adapters.sdk import resolve_endpoint_definitions


def _route_spec(
    *,
    owner: str = "User Profile",
    method_name: str = "Get Report",
    route_id: str = "route-1",
    doc: dict | None = None,
    path: str = "/users/{id}",
    policies: dict | None = None,
):
    return SimpleNamespace(
        id=route_id,
        owner=owner,
        method_name=method_name,
        http_method="GET",
        path=path,
        options=SimpleNamespace(stream=False, policies=policies or {}),
        doc=doc or {},
        type_info=SimpleNamespace(parameters={"id": str}),
        interfaces={},
    )


def _resolved(*routes, endpoints=None, access="inherit"):
    ctx = SimpleNamespace(routes=tuple(routes))
    return resolve_endpoint_definitions(
        ctx,
        endpoints,
        access=access,
        interface="cli",
        surface_name="test",
        extension_fields=CLI_EXTENSION_FIELDS,
    )


def _map(route, definition=None, *, access="inherit") -> CliRouteMapping:
    (resolved,) = _resolved(route, endpoints={route.id: dict(definition or {})})
    return map_endpoint_definition(resolved, access=access, surface_name="test")


def test_shell_token_normalization() -> None:
    assert shell_token("User Profile") == "user-profile"
    assert shell_token("get_report") == "get-report"
    assert shell_token("User@#$") == "user"
    assert shell_token("") == "command"
    assert shell_token(None) == "command"


def test_command_tokens_normal() -> None:
    route = _route_spec(owner="User", method_name="List")
    assert command_tokens_for_route(route) == ("user", "list")


def test_default_membership_maps_every_selected_route() -> None:
    first = _route_spec(route_id="first", owner="User", method_name="List")
    second = _route_spec(route_id="second", owner="Order", method_name="List")

    mappings = map_endpoint_definitions(_resolved(first, second), surface_name="test")

    assert [mapping.command for mapping in mappings] == [("user", "list"), ("order", "list")]
    assert all(isinstance(mapping, CliRouteMapping) for mapping in mappings)


def test_selected_endpoint_maps_owner_command() -> None:
    mapping = _map(_route_spec())

    assert mapping.command == ("user-profile", "get-report")
    assert mapping.group == "default"
    assert mapping.output == "json"
    assert mapping.auth == "public"
    assert mapping.policy_overrides == {}


def test_logical_name_formats_as_command_path() -> None:
    mapping = _map(_route_spec(), {"name": "admin.users"})

    assert mapping.command == ("admin", "users")


def test_cli_command_overrides_logical_name_formatting() -> None:
    mapping = _map(_route_spec(), {"name": "tasks.list", "command": "admin users"})

    assert mapping.command == ("admin", "users")


def test_cli_group_and_explicit_tags_are_recorded() -> None:
    route = _route_spec(doc={"tags": ["users"]})
    mapping = _map(route, {"group": "admin", "tags": ["ops"]})

    assert mapping.group == "admin"
    assert mapping.tags == ("users", "ops")


def test_documentation_inherits_from_graph_without_override() -> None:
    route = _route_spec(doc={"description": "List users"})

    mapping = _map(route)

    assert mapping.description == "List users"
    assert mapping.short_help is None


def test_summary_and_description_render_as_long_help() -> None:
    route = _route_spec(doc={"summary": "Short", "description": "Long body"})

    mapping = _map(route)

    assert mapping.description == "Short\n\nLong body"
    assert mapping.short_help == "Short"


def test_cli_description_replaces_graph_description() -> None:
    route = _route_spec(doc={"description": "List users"})

    mapping = _map(route, {"description": "Override"})

    assert mapping.description == "Override"


def test_cli_description_and_short_help_have_distinct_scopes() -> None:
    route = _route_spec(doc={"summary": "Short", "description": "Long body"})

    mapping = _map(route, {"description": "Custom body", "short_help": "Custom short"})

    assert mapping.description == "Short\n\nCustom body"
    assert mapping.short_help == "Custom short"
    assert _map(route, {"description": ""}).description == "Short"
    assert _map(route).description == "Short\n\nLong body"


@pytest.mark.parametrize("access", ["inherit", "required", "public"])
def test_access_policy_is_explicit(access: str) -> None:
    mapping = _map(_route_spec(), {"access": access})

    assert mapping.auth == ("public" if access == "inherit" else access)
    assert mapping.policy_overrides == (
        {"auth": {"enabled": True, "required": True}}
        if access == "required"
        else {"auth": {"enabled": False, "required": False}}
        if access == "public"
        else {}
    )


def test_builder_access_applies_to_fully_inherited_endpoint() -> None:
    (resolved,) = _resolved(_route_spec())

    mapping = map_endpoint_definition(resolved, access="required", surface_name="test")

    assert mapping.auth == "required"
    assert mapping.policy_overrides == {"auth": {"enabled": True, "required": True}}


def test_required_builder_access_wins_over_a_public_endpoint() -> None:
    (resolved,) = _resolved(_route_spec(), endpoints={"route-1": {"access": "public"}})

    mapping = map_endpoint_definition(resolved, access="required", surface_name="test")

    assert mapping.auth == "required"
    assert mapping.policy_overrides == {"auth": {"enabled": True, "required": True}}


def test_route_auth_policy_supplies_inherited_access_without_overrides() -> None:
    route = _route_spec(policies={"auth": {"enabled": True, "required": True}})

    mapping = _map(route)

    assert mapping.auth == "required"
    assert mapping.policy_overrides == {}


def test_disabled_route_policy_resolves_public_access() -> None:
    route = _route_spec(policies={"auth": {"enabled": False}})

    mapping = _map(route)

    assert mapping.auth == "public"
    assert mapping.policy_overrides == {}


def test_access_bool_alias_is_rejected() -> None:
    with pytest.raises(TypeError, match="inherit, required, or public"):
        _map(_route_spec(), {"access": True})


def test_disabled_endpoint_records_enabled_false() -> None:
    mapping = _map(_route_spec(), {"enabled": False})

    assert mapping.enabled is False


def test_duplicate_command_paths_raise() -> None:
    first = _route_spec(route_id="first", owner="User", method_name="List")
    second = _route_spec(route_id="second", owner="User", method_name="List")

    with pytest.raises(ValueError, match="Duplicate CLI command"):
        map_endpoint_definitions(_resolved(first, second), surface_name="test")


@pytest.mark.parametrize("output", ["json", "ndjson", "text"])
def test_cli_output_accepts_supported_formats(output: str) -> None:
    assert _map(_route_spec(), {"output": output}).output == output


def test_cli_output_rejects_unsupported_format() -> None:
    with pytest.raises(ValueError, match="CLI command output must be 'json', 'ndjson', or 'text'."):
        _map(_route_spec(), {"output": "yaml"})


def test_cli_run_in_selects_the_process_of_the_endpoint() -> None:
    assert _map(_route_spec()).run_in == "worker"
    assert _map(_route_spec(), {"run_in": "service"}).run_in == "service"


@pytest.mark.parametrize("value", ["runtime", True, None])
def test_cli_run_in_rejects_other_values(value: object) -> None:
    with pytest.raises(ValueError, match="run_in must be 'worker' or 'service'"):
        _map(_route_spec(), {"run_in": value})


def test_invalid_logical_name_is_rejected() -> None:
    with pytest.raises(ValueError, match="lowercase dot-separated logical name"):
        _map(_route_spec(), {"name": "Bad.Name"})


def test_cli_command_override_must_be_a_non_empty_path() -> None:
    with pytest.raises(TypeError, match="string"):
        _map(_route_spec(), {"command": 5})
    with pytest.raises(ValueError, match="command path"):
        _map(_route_spec(), {"command": "   "})


def test_cli_native_command_keywords_pass_through_to_the_native_command() -> None:
    mapping = _map(_route_spec(), {"epilog": "Epilog", "hidden": True})

    assert mapping.native_options == {"epilog": "Epilog", "hidden": True}


def test_removed_nested_adapters_grammar_is_rejected() -> None:
    with pytest.raises(TypeError, match="unknown option 'adapters'"):
        _map(_route_spec(), {"adapters": {"cli": {"group": "admin"}}})


def test_flat_definition_rejects_unknown_fields() -> None:
    with pytest.raises(TypeError, match="unknown option 'transform_args'"):
        _map(_route_spec(), {"transform_args": []})


def test_cli_argument_flags_compile_for_native_conversion() -> None:
    mapping = _map(
        _route_spec(),
        {"arguments": {"id": {"flags": ["--user-id", "-u"], "show_default": True}}},
    )

    parameter = mapping.cli_options.parameters["id"]
    assert parameter.kind == "option"
    assert parameter.param_decls == ("--user-id", "-u")
    assert parameter.native_options == {"show_default": True}

    common_arguments = mapping.cli_options.arguments["id"]
    assert "flags" not in common_arguments
    assert "show_default" not in common_arguments


def test_cli_positional_compiles_to_argument_presentation() -> None:
    positional = _map(_route_spec(), {"arguments": {"id": {"positional": True}}})
    optional = _map(_route_spec(), {"arguments": {"id": {"positional": False}}})
    inferred = _map(_route_spec(), {"arguments": {"id": {}}})

    assert positional.cli_options.parameters["id"].kind == "argument"
    assert optional.cli_options.parameters["id"].kind is None
    # Common-only overrides carry no CLI presentation record; the adapter
    # keeps its path-based inference.
    assert "id" not in inferred.cli_options.parameters


def test_cli_positional_must_be_a_boolean() -> None:
    with pytest.raises(TypeError, match="boolean"):
        _map(_route_spec(), {"arguments": {"id": {"positional": "yes"}}})


def test_cli_argument_flags_must_be_a_non_empty_flag_list() -> None:
    for bad_flags in ("--x", [], ["--x", ""]):
        with pytest.raises(TypeError, match="flags"):
            _map(_route_spec(), {"arguments": {"id": {"flags": bad_flags}}})


def test_cli_arguments_reject_retired_nested_parameter_fields() -> None:
    with pytest.raises(TypeError, match="'flags' or 'positional'"):
        _map(_route_spec(), {"arguments": {"id": {"kind": "option"}}})
    with pytest.raises(TypeError, match="use 'flags'"):
        _map(_route_spec(), {"arguments": {"id": {"param_decls": ["--x"]}}})
    with pytest.raises(TypeError, match="native parameter keywords"):
        _map(_route_spec(), {"arguments": {"id": {"native_options": {"show_default": True}}}})
    with pytest.raises(TypeError, match="description"):
        _map(_route_spec(), {"arguments": {"id": {"help": "Identifier"}}})


def test_cli_arguments_reject_duplicate_flags() -> None:
    with pytest.raises(ValueError, match="--x"):
        _map(
            _route_spec(),
            {
                "arguments": {
                    "id": {"flags": ["--x"]},
                    "name": {"flags": ["--x", "-n"]},
                }
            },
        )


def test_cli_arguments_reject_framework_output_flag_collision() -> None:
    with pytest.raises(ValueError, match="--output"):
        _map(_route_spec(), {"arguments": {"id": {"flags": ["--output"]}}})


def test_cli_arguments_reject_binding_bypass_native_keywords() -> None:
    for reserved in ("parser", "click_type", "type", "callback"):
        with pytest.raises(TypeError, match="resolved argument contract"):
            _map(_route_spec(), {"arguments": {"id": {reserved: str}}})
