"""The ``{"append": text}`` form for endpoint and argument text fields."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from stackemic.adapters.sdk.endpoint_definitions import resolve_endpoint_definitions
from stackemic.adapters.sdk.endpoint_metadata import resolve_endpoint_metadata
from stackemic.core.contracts.config import ConfigGraph, RouteSpec


def _route(doc=None):
    return RouteSpec(
        id="global:Task:get:GET:/task/get",
        owner="Task",
        path="/task/get",
        http_method="GET",
        method_name="get",
        doc=doc or {},
    )


def _metadata(definition, route):
    return resolve_endpoint_metadata(definition, route, interface="cli", surface_name="default")


def _layers(route, first, second):
    graph = ConfigGraph(defer_hash=True)
    graph.add_route(route)
    ctx = SimpleNamespace(routes=tuple(graph.iter_routes()), config=graph)
    return resolve_endpoint_definitions(
        ctx,
        {"Task.get": first},
        extend={"Task.get": second},
        interface="cli",
        surface_name="default",
    )[0].definition


def test_append_on_graph_value():
    route = _route({"summary": "Graph"})
    assert _metadata({"summary": {"append": "More"}}, route).summary == "Graph\n\nMore"
    assert _metadata({"description": {"append": "Only"}}, _route()).description == "Only"


def test_append_on_authored_value():
    definition = _layers(_route(), {"summary": "A"}, {"summary": {"append": "B"}})
    assert definition["summary"] == "A\n\nB"
    assert _layers(_route(), {"summary": {"append": "A"}}, {"summary": {"append": "B"}})[
        "summary"
    ] == {"append": "A\n\nB"}


def test_replace_after_append():
    definition = _layers(_route(), {"summary": {"append": "A"}}, {"summary": "Final"})
    assert definition["summary"] == "Final"


def test_invalid_mapping_is_rejected():
    for bad in ({"append": 1}, {"append": "x", "other": "y"}, {"prepend": "x"}, 3):
        with pytest.raises(TypeError, match="append"):
            _metadata({"summary": bad}, _route())
