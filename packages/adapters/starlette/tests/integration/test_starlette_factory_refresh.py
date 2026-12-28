# Factory source bindings such as data and entry are injected by the Factory metaclass.
# ruff: noqa: F821

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from stackemic import GET, BaseModel, Factory, Stack, Stackemic
from stackemic.adapters.sdk import FactoryRouteGroup
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.tooling.testing.helpers import LifespanTestClient

CATALOG: list[str] = ["alpha"]


class Catalog(Factory, refreshable=True):
    def load(self):
        return SimpleNamespace(
            entries=[SimpleNamespace(name=name.capitalize(), slug=name) for name in CATALOG]
        )

    for entry in data.entries:

        class Item(Stack(BaseModel)):
            __name__ = f"{entry.name}Item"

            @GET(f"items/{entry.slug}", auth=False)
            def read(self) -> dict:
                return {"item": entry.slug}


class Fixed(Stack(BaseModel)):
    @GET("ping", auth=False)
    def ping(self) -> dict:
        return {"pong": True}


@pytest.fixture(autouse=True)
def _reset_catalog():
    CATALOG[:] = ["alpha"]
    yield
    CATALOG[:] = ["alpha"]


def _app() -> Stackemic:
    return Stackemic(
        "starlette-refresh",
        stacks=[Fixed],
        factories=[Catalog],
        adapters=[StarletteAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )


def _item(slug: str) -> str:
    return f"/{slug}item/items/{slug}"


def _refresh(app: Stackemic):
    return asyncio.run(app.factories.refresh(Catalog))


def test_refresh_adds_and_removes_routes_while_serving() -> None:
    app = _app()

    with LifespanTestClient(app.app) as client:
        assert client.get(_item("alpha")).json() == {"item": "alpha"}
        assert client.get(_item("beta")).status_code == 404

        CATALOG.append("beta")
        assert _refresh(app).changed is True
        assert client.get(_item("beta")).json() == {"item": "beta"}
        assert client.get(_item("alpha")).json() == {"item": "alpha"}
        assert client.get("/fixed/ping").json() == {"pong": True}

        CATALOG.remove("alpha")
        assert _refresh(app).changed is True
        assert client.get(_item("alpha")).status_code == 404
        assert client.get(_item("beta")).json() == {"item": "beta"}
        assert client.get("/fixed/ping").json() == {"pong": True}


def test_factory_routes_live_in_one_route_group() -> None:
    app = _app()

    groups = [route for route in app.app.router.routes if isinstance(route, FactoryRouteGroup)]

    assert [group.factory for group in groups] == [next(iter(app.factories.revisions()))]
    assert [route.path for route in groups[0].routes] == [_item("alpha")]


def test_a_route_captured_before_a_refresh_finishes_on_its_own_revision() -> None:
    app = _app()
    group = next(route for route in app.app.router.routes if isinstance(route, FactoryRouteGroup))
    captured = group.routes[0]

    with LifespanTestClient(app.app):
        CATALOG[:] = ["beta"]
        _refresh(app)
        assert _item("alpha") not in [route.path for route in group.routes]

        messages: list[dict] = []

        async def receive() -> dict:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict) -> None:
            messages.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": _item("alpha"),
            "raw_path": _item("alpha").encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [],
            "client": ("testclient", 50000),
            "server": ("testserver", 80),
            "app": app.app,
            "path_params": {},
            "state": {},
        }
        asyncio.run(captured.handle(scope, receive, send))

    start = next(message for message in messages if message["type"] == "http.response.start")
    assert start["status"] == 200


def test_refresh_updates_the_projection_and_runtime_artifacts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = _app()
    CATALOG[:] = ["beta"]

    with caplog.at_level("WARNING", logger="stackemic.factories"):
        _refresh(app)

    projected = {exposure.route_id for exposure in app.outputs["starlette"].projection.routes}
    assert projected == {route.id for route in app.config.routes}
    assert [record for record in caplog.records if record.name == "stackemic.factories"] == []
