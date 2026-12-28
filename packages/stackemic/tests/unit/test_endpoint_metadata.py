"""Focused coverage for shared endpoint metadata resolution and help rendering."""

from __future__ import annotations

import pytest
from stackemic.adapters.sdk.endpoint_metadata import (
    ResolvedEndpointMetadata,
    render_endpoint_help,
    resolve_endpoint_metadata,
)
from stackemic.adapters.sdk.routes import route_description
from stackemic.core.contracts.config import RouteSpec


def _route(doc=None):
    return RouteSpec(
        id="global:Task:get:GET:/task/get",
        owner="Task",
        path="/task/get",
        http_method="GET",
        method_name="get",
        doc=doc,
    )


def _resolve(route, definition, *, interface="cli", surface_name="review", selector=None):
    return resolve_endpoint_metadata(
        definition,
        route,
        interface=interface,
        surface_name=surface_name,
        selector=selector,
    )


DOCSTRING_DOC = {"summary": "Fetch one task.", "description": "Returns the tracked task body."}


class TestInheritedDocs:
    def test_omitted_docs_inherit_graph_summary_and_description(self):
        resolved = _resolve(_route(DOCSTRING_DOC), {})

        assert resolved.summary == "Fetch one task."
        assert resolved.description == "Returns the tracked task body."

    def test_summary_only_docstring_stays_in_summary(self):
        resolved = _resolve(_route({"summary": "Fetch one task."}), {})

        assert resolved.summary == "Fetch one task."
        assert resolved.description == ""

    def test_explicit_fields_override_graph_independently(self):
        resolved = _resolve(
            _route(DOCSTRING_DOC),
            {"description": "Operator-facing body."},
        )

        assert resolved.summary == "Fetch one task."
        assert resolved.description == "Operator-facing body."

    @pytest.mark.parametrize("field", ["summary", "description"])
    def test_empty_string_explicitly_clears_field(self, field):
        resolved = _resolve(_route(DOCSTRING_DOC), {field: ""})

        assert getattr(resolved, field) == ""

    @pytest.mark.parametrize("field", ["summary", "description"])
    @pytest.mark.parametrize("value", [None, 5, ["text"]])
    def test_non_string_doc_values_are_rejected(self, field, value):
        with pytest.raises(TypeError, match=f"'{field}'"):
            _resolve(_route(DOCSTRING_DOC), {field: value})

    def test_interface_doc_overrides_graph_layer_but_not_explicit_fields(self):
        doc = {
            "summary": "Fetch one task.",
            "description": "Graph body.",
            "mcp": {"description": "MCP-only body."},
        }
        inherited = _resolve(_route(doc), {}, interface="mcp")
        overridden = _resolve(_route(doc), {"description": "Explicit."}, interface="mcp")

        assert inherited.summary == "Fetch one task."
        assert inherited.description == "MCP-only body."
        assert overridden.description == "Explicit."

    def test_other_interface_doc_does_not_leak(self):
        doc = {"summary": "Fetch one task.", "cli": {"description": "CLI body."}}

        resolved = _resolve(_route(doc), {}, interface="mcp")

        assert resolved.description == ""


class TestTagUnion:
    def test_omitted_tags_inherit_graph_tags_with_interface_union(self):
        doc = {"tags": ["tracker"], "cli": {"tags": ["operator"]}}
        route = _route(doc)

        resolved = _resolve(route, {}, interface="cli")

        assert resolved.tags == ("tracker", "operator")

    def test_explicit_tags_append_with_stable_dedup(self):
        doc = {"tags": ["tracker", "shared"]}
        resolved = _resolve(_route(doc), {"tags": ["shared", "operator", "tracker"]})

        assert resolved.tags == ("tracker", "shared", "operator")

    def test_empty_explicit_tags_add_nothing(self):
        doc = {"tags": ["tracker"]}
        resolved = _resolve(_route(doc), {"tags": []})

        assert resolved.tags == ("tracker",)

    @pytest.mark.parametrize("value", [None, "tracker", 5, {"tracker"}, ["tracker", 5]])
    def test_invalid_tag_containers_are_rejected(self, value):
        with pytest.raises(TypeError, match="tags"):
            _resolve(_route(), {"tags": value})


class TestEnabledAndName:
    def test_enabled_defaults_to_true(self):
        assert _resolve(_route(DOCSTRING_DOC), {}).enabled is True

    def test_explicit_enabled_false_is_kept(self):
        resolved = _resolve(_route(DOCSTRING_DOC), {"enabled": False})

        assert resolved.enabled is False

    @pytest.mark.parametrize("value", [None, 1, "false"])
    def test_non_boolean_enabled_is_rejected(self, value):
        with pytest.raises(TypeError, match="enabled"):
            _resolve(_route(DOCSTRING_DOC), {"enabled": value})

    def test_omitted_name_is_none_and_native_naming_stays_with_adapters(self):
        assert _resolve(_route(DOCSTRING_DOC), {}).name is None

    def test_valid_logical_name_is_kept(self):
        resolved = _resolve(_route(DOCSTRING_DOC), {"name": "tasks.list"})

        assert resolved.name == "tasks.list"

    @pytest.mark.parametrize(
        "value",
        ["Tasks.List", "", "tasks..list", ".tasks", "tasks.", "tasks list", "task:post", "-tasks"],
    )
    def test_invalid_logical_names_are_rejected(self, value):
        with pytest.raises(ValueError, match="logical name"):
            _resolve(_route(DOCSTRING_DOC), {"name": value})

    @pytest.mark.parametrize("value", [None, 5, ["tasks.list"]])
    def test_non_string_names_are_rejected(self, value):
        with pytest.raises(TypeError, match="name"):
            _resolve(_route(DOCSTRING_DOC), {"name": value})

    def test_validation_error_names_interface_surface_and_selector(self):
        with pytest.raises(ValueError) as excinfo:
            _resolve(
                _route(DOCSTRING_DOC),
                {"name": "Bad Name"},
                interface="mcp",
                surface_name="ops",
                selector="Task.get",
            )

        message = str(excinfo.value)
        assert "mcp surface 'ops'" in message
        assert "Task.get" in message


class TestRenderHelp:
    def test_renders_summary_only(self):
        assert render_endpoint_help("Fetch one task.", "") == "Fetch one task."

    def test_renders_summary_and_description_with_blank_line(self):
        assert (
            render_endpoint_help("Fetch one task.", "Returns the tracked task body.")
            == "Fetch one task.\n\nReturns the tracked task body."
        )

    def test_renders_description_only(self):
        assert render_endpoint_help("", "Body only.") == "Body only."

    def test_identical_paragraphs_are_not_duplicated(self):
        assert render_endpoint_help("Same text.", "Same text.") == "Same text."

    def test_renders_empty_help_without_docs(self):
        assert render_endpoint_help("", "") == ""

    def test_rendered_help_feeds_full_text_from_resolved_metadata(self):
        resolved = _resolve(_route(DOCSTRING_DOC), {})

        assert isinstance(resolved, ResolvedEndpointMetadata)
        assert render_endpoint_help(resolved.summary, resolved.description) == (
            "Fetch one task.\n\nReturns the tracked task body."
        )


class TestSharedRouteDescriptionFallback:
    def test_summary_fallback_applies_to_every_interface(self):
        route = _route({"summary": "Fetch one task."})

        assert route_description(route, interface="cli") == "Fetch one task."
        assert route_description(route, interface="mcp") == "Fetch one task."

    def test_description_still_wins_over_summary(self):
        route = _route({"summary": "Fetch one task.", "description": "Full body."})

        assert route_description(route, interface="cli") == "Full body."

    def test_interface_local_description_wins_first(self):
        route = _route(
            {
                "summary": "Fetch one task.",
                "description": "Graph body.",
                "cli": {"description": "CLI body."},
            }
        )

        assert route_description(route, interface="cli") == "CLI body."

    def test_missing_docs_return_none(self):
        assert route_description(_route(), interface="cli") is None
