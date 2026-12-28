# Factory source bindings such as data and entry are injected by the Factory metaclass.
# ruff: noqa: F821

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from stackemic import GET, BaseModel, Factory, Stack, Stackemic
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.adapters.webmcp import WebMCPAdapter
from stackemic.databases import SQLite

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


@pytest.fixture(autouse=True)
def _reset_catalog():
    CATALOG[:] = ["alpha"]
    yield
    CATALOG[:] = ["alpha"]


def _app() -> Stackemic:
    return Stackemic(
        "webmcp-refresh",
        factories=[Catalog],
        adapters=[StarletteAdapter(), WebMCPAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )


def test_webmcp_surface_keeps_its_identity_and_follows_the_refresh() -> None:
    app = _app()
    surface = app.webmcp.surface("catalog", endpoints="*")
    before = set(surface.route_ids)
    assert len(before) == 1

    CATALOG.append("beta")
    receipt = asyncio.run(app.factories.refresh(Catalog))

    assert app.webmcp._surfaces["catalog"] is surface
    assert set(surface.route_ids) == before | set(receipt.added)
    assert set(surface.overrides) == set(surface.route_ids)
    assert app.webmcp._ctx is app.adapter_contexts["webmcp"]


def test_webmcp_surface_drops_removed_routes() -> None:
    CATALOG[:] = ["alpha", "beta"]
    app = _app()
    surface = app.webmcp.surface("catalog", endpoints="*")
    assert len(surface.route_ids) == 2
    CATALOG[:] = ["beta"]

    receipt = asyncio.run(app.factories.refresh(Catalog))

    assert len(receipt.removed) == 1
    assert len(surface.route_ids) == 1
    assert not set(surface.route_ids) & set(receipt.removed)


class Base(Stack(BaseModel)):
    @GET("base", auth=False)
    def read(self) -> dict:
        return {"base": "read"}


def test_webmcp_factory_selector_follows_the_refresh_next_to_authored_routes() -> None:
    app = Stackemic(
        "webmcp-factory-selector",
        stacks=[Base],
        factories=[Catalog],
        adapters=[StarletteAdapter(), WebMCPAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    surface = app.webmcp.surface("catalog", endpoints=["Base.read", "Catalog.*"])
    base_ids = {route.id for route in app.config.routes if route.owner.endswith("Base")}
    assert len(surface.route_ids) == 2
    assert base_ids < set(surface.route_ids)

    CATALOG[:] = ["beta", "gamma"]
    receipt = asyncio.run(app.factories.refresh(Catalog))

    assert len(receipt.added) == 2 and len(receipt.removed) == 1
    assert set(surface.route_ids) == base_ids | set(receipt.added)
