from __future__ import annotations

import pytest
from stackemic.adapters.sdk import FactoryRouteGroup, flatten_factory_route_groups
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Match, NoMatchFound, Route
from starlette.testclient import TestClient


def _route(path: str, body: str, name: str) -> Route:
    async def endpoint(request: Request) -> PlainTextResponse:
        return PlainTextResponse(body)

    return Route(path, endpoint, methods=["GET"], name=name)


def _group(*routes: Route) -> FactoryRouteGroup:
    return FactoryRouteGroup("module.Catalog", routes, match=Match, no_match=NoMatchFound)


def test_group_serves_its_routes_inside_a_starlette_app() -> None:
    group = _group(_route("/a", "route a", "route_a"), _route("/b", "route b", "route_b"))
    client = TestClient(Starlette(routes=[group]))

    assert client.get("/a").text == "route a"
    assert client.get("/b").text == "route b"


def test_group_reports_a_partial_match_as_method_not_allowed() -> None:
    client = TestClient(Starlette(routes=[_group(_route("/a", "route a", "route_a"))]))

    assert client.post("/a").status_code == 405


def test_group_does_not_match_unknown_paths() -> None:
    client = TestClient(Starlette(routes=[_group(_route("/a", "route a", "route_a"))]))

    assert client.get("/missing").status_code == 404


def test_replace_swaps_the_served_routes() -> None:
    group = _group(_route("/old", "old", "old"))
    client = TestClient(Starlette(routes=[group]))
    assert client.get("/old").status_code == 200

    group.replace([_route("/new", "new", "new")])

    assert client.get("/new").text == "new"
    assert client.get("/old").status_code == 404


def test_url_path_for_resolves_inner_names() -> None:
    group = _group(_route("/a", "route a", "route_a"), _route("/b/{item}", "route b", "route_b"))

    assert str(group.url_path_for("route_a")) == "/a"
    assert str(group.url_path_for("route_b", item="x")) == "/b/x"
    with pytest.raises(NoMatchFound):
        group.url_path_for("unknown")


def test_flatten_yields_inner_routes_in_place_of_groups() -> None:
    plain = _route("/plain", "plain", "plain")
    first = _route("/a", "route a", "route_a")
    second = _route("/b", "route b", "route_b")

    flattened = list(flatten_factory_route_groups([plain, _group(first, second)]))

    assert flattened == [plain, first, second]
