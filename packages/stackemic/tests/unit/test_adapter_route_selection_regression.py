from __future__ import annotations

from types import SimpleNamespace

from stackemic.adapters.sdk.routes import route_description, route_tags


def _route():
    return SimpleNamespace(
        owner="Item",
        method_name="list",
        id="item-list",
        path="/items",
        application_id="catalog",
        stack_scope_id="items",
        doc={"tags": ["public", "public"], "cli": {"tags": ["shell", "public"]}},
    )


def test_cli_tags_remain_interface_scoped():
    route = _route()
    assert route_tags(route, interface="cli") == ("public", "shell")
    assert route_tags(route) == ("public",)


def test_summary_fallback_is_shared_by_endpoint_projections():
    route = _route()
    route.doc = {"summary": "List items"}
    assert route_description(route) == "List items"
    assert route_description(route, interface="cli") == "List items"
    assert route_description(route, interface="mcp") == "List items"


def test_cli_description_overrides_do_not_change_http_or_mcp_description():
    route = _route()
    route.doc = {"description": "Read items", "cli": {"description": "Print items"}}
    assert route_description(route) == "Read items"
    assert route_description(route, interface="mcp") == "Read items"
    assert route_description(route, interface="cli") == "Print items"
