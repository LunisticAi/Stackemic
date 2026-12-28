"""Focused coverage for the shared endpoint access resolver and policy overrides."""

from __future__ import annotations

import dataclasses

import pytest
from stackemic.adapters.sdk.endpoint_access import (
    ResolvedEndpointAccess,
    endpoint_policy_overrides,
    resolve_endpoint_access,
)
from stackemic.core.contracts.config import RouteOptions, RouteSpec


def _route(policies=None):
    return RouteSpec(
        id="global:Task:get:GET:/task/get",
        owner="Task",
        path="/task/get",
        http_method="GET",
        method_name="get",
        options=RouteOptions(policies=policies or {}),
    )


def _resolve(
    route,
    builder_access="inherit",
    *authored,
    interface="cli",
    surface_name="review",
    selector=None,
):
    return resolve_endpoint_access(
        builder_access,
        *authored,
        route=route,
        interface=interface,
        surface_name=surface_name,
        selector=selector,
    )


class TestLayerPrecedence:
    def test_builder_access_decides_when_not_inherit(self):
        resolved = _resolve(_route(), "required")

        assert resolved.access == "required"
        assert resolved.policy_overrides == {"auth": {"enabled": True, "required": True}}

    def test_builder_inherit_falls_through_to_endpoint_dictionary(self):
        resolved = _resolve(_route(), "inherit", {"access": "required"})

        assert resolved.access == "required"
        assert resolved.policy_overrides == {"auth": {"enabled": True, "required": True}}

    def test_the_component_layer_overrides_the_common_layer(self):
        resolved = _resolve(_route(), "inherit", {"access": "required"}, {"access": "public"})

        assert resolved.access == "public"
        assert resolved.policy_overrides == {"auth": {"enabled": False, "required": False}}

    def test_inherit_in_the_component_layer_keeps_the_common_layer(self):
        resolved = _resolve(_route(), "inherit", {"access": "required"}, {"access": "inherit"})

        assert resolved.access == "required"

    def test_a_narrower_layer_decides_when_the_builder_inherits(self):
        resolved = _resolve(_route(), "inherit", {"access": "public"}, {"access": "required"})

        assert resolved.access == "required"

    @pytest.mark.parametrize(
        "authored",
        [
            ({"access": "required"},),
            ({"access": "inherit"}, {"access": "required"}),
            ({"access": "required"}, {"access": "inherit"}),
        ],
    )
    def test_a_public_builder_never_opens_a_required_endpoint(self, authored):
        resolved = _resolve(_route(), "public", *authored)

        assert resolved.access == "required"
        assert resolved.policy_overrides == {"auth": {"enabled": True, "required": True}}

    def test_an_endpoint_never_opens_a_required_builder(self):
        resolved = _resolve(_route(), "required", {"access": "public"})

        assert resolved.access == "required"

    def test_a_public_builder_opens_endpoints_that_do_not_decide(self):
        route = _route(policies={"auth": {"enabled": True}})

        assert _resolve(route, "public").access == "public"
        assert _resolve(route, "public", {"access": "inherit"}).access == "public"

    def test_the_builder_value_does_not_hide_an_invalid_endpoint_value(self):
        with pytest.raises(ValueError, match="inherit, required, or public"):
            _resolve(_route(), "required", {"access": "sometimes"})

    def test_endpoint_level_inherit_retains_builder_decision(self):
        resolved = _resolve(_route(), "required", {"access": "inherit"})

        assert resolved.access == "required"
        assert resolved.policy_overrides == {"auth": {"enabled": True, "required": True}}

    def test_authored_layers_without_access_key_are_not_decisions(self):
        resolved = _resolve(
            _route(policies={"auth": {"enabled": True}}), "inherit", {"tags": ["x"]}
        )

        assert resolved.access == "required"
        assert resolved.policy_overrides == {}


class TestInheritedRoutePolicy:
    def test_fully_inherited_route_resolves_from_enabled_required_policy(self):
        resolved = _resolve(_route(policies={"auth": {"enabled": True, "required": True}}))

        assert resolved.access == "required"
        assert resolved.policy_overrides == {}

    def test_fully_inherited_route_defaults_required_to_true(self):
        resolved = _resolve(_route(policies={"auth": {"enabled": True}}))

        assert resolved.access == "required"

    def test_fully_inherited_route_with_optional_enabled_policy_is_public(self):
        resolved = _resolve(_route(policies={"auth": {"enabled": True, "required": False}}))

        assert resolved.access == "public"

    def test_fully_inherited_route_with_disabled_policy_is_public(self):
        resolved = _resolve(_route(policies={"auth": {"enabled": False}}))

        assert resolved.access == "public"

    def test_fully_inherited_route_without_policy_is_public(self):
        resolved = _resolve(_route())

        assert resolved.access == "public"
        assert resolved.policy_overrides == {}

    def test_policy_overrides_are_emitted_only_for_explicit_decisions(self):
        inherited = _resolve(_route(policies={"auth": {"enabled": True}}))
        explicit = _resolve(_route(policies={"auth": {"enabled": True}}), "public")

        assert inherited.policy_overrides == {}
        assert explicit.access == "public"
        assert explicit.policy_overrides == {"auth": {"enabled": False, "required": False}}


class TestAccessValueContract:
    @pytest.mark.parametrize("value", [True, False, None, 1])
    def test_bool_and_null_access_aliases_are_rejected(self, value):
        with pytest.raises(TypeError, match="inherit, required, or public"):
            _resolve(_route(), value)

    @pytest.mark.parametrize("value", [True, None])
    def test_bool_and_null_access_in_authored_layers_is_rejected(self, value):
        with pytest.raises(TypeError, match="inherit, required, or public"):
            _resolve(_route(), "inherit", {"access": value})

    @pytest.mark.parametrize("value", ["auth", "Required", "PUBLIC", ""])
    def test_unknown_access_strings_are_rejected(self, value):
        with pytest.raises(ValueError, match="inherit, required, or public"):
            _resolve(_route(), value)

    def test_rejection_names_interface_surface_and_selector(self):
        with pytest.raises(ValueError) as excinfo:
            _resolve(
                _route(),
                "sometimes",
                interface="mcp",
                surface_name="ops",
                selector="Task.get",
            )

        message = str(excinfo.value)
        assert "mcp surface 'ops'" in message
        assert "Task.get" in message


class TestPolicyOverrideHelper:
    def test_required_decision_maps_to_enabled_required_policy(self):
        assert endpoint_policy_overrides("required") == {
            "auth": {"enabled": True, "required": True}
        }

    def test_public_decision_maps_to_disabled_policy(self):
        assert endpoint_policy_overrides("public") == {
            "auth": {"enabled": False, "required": False}
        }

    def test_inherit_emits_no_overrides(self):
        assert endpoint_policy_overrides("inherit") == {}

    def test_invalid_access_value_is_rejected(self):
        with pytest.raises(ValueError, match="inherit, required, or public"):
            endpoint_policy_overrides("sometimes")


class TestResolvedRecord:
    def test_record_is_frozen(self):
        resolved = _resolve(_route(), "required")

        assert isinstance(resolved, ResolvedEndpointAccess)
        with pytest.raises(dataclasses.FrozenInstanceError):
            resolved.access = "public"

    def test_native_auth_callables_stay_outside_the_access_contract(self):
        """Only the 'access' key is consulted; native options are never access input."""

        native_options = {"auth": lambda request: True}
        resolved = _resolve(_route(), "inherit", {"tags": ["x"]}, native_options)

        assert resolved.access == "public"
