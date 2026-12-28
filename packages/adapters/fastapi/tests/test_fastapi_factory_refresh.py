# Factory source bindings such as data and entry are injected by the Factory metaclass.
# ruff: noqa: F821

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from stackemic import GET, BaseModel, Factory, Stack, Stackemic
from stackemic.adapters.fastapi import FastAPIAdapter
from stackemic.adapters.sdk import FactoryRouteGroup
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
        "fastapi-refresh",
        stacks=[Fixed],
        factories=[Catalog],
        adapters=[FastAPIAdapter()],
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
    probe = FastAPI()
    probe.router.routes.append(captured)

    with LifespanTestClient(app.app):
        CATALOG[:] = ["beta"]
        _refresh(app)
        assert _item("alpha") not in [route.path for route in group.routes]

        response = TestClient(probe).get(_item("alpha"))

    assert response.status_code == 200
    assert response.json() == {"item": "alpha"}


def test_refresh_updates_the_projection_and_runtime_artifacts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = _app()
    CATALOG[:] = ["beta"]

    with caplog.at_level("WARNING", logger="stackemic.factories"):
        _refresh(app)

    projected = {exposure.route_id for exposure in app.outputs["fastapi"].projection.routes}
    assert projected == {route.id for route in app.config.routes}
    assert [record for record in caplog.records if record.name == "stackemic.factories"] == []


def test_openapi_document_follows_the_refresh() -> None:
    app = _app()

    before = app.app.openapi()["paths"]
    assert _item("alpha") in before

    CATALOG[:] = ["beta"]
    _refresh(app)

    after = app.app.openapi()["paths"]
    assert _item("beta") in after
    assert _item("alpha") not in after
    assert "/fixed/ping" in after
