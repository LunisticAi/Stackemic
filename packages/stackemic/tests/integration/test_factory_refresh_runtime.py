# Factory source bindings such as data and entry are injected by the Factory metaclass.
# ruff: noqa: F821

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastmcp import Client
from fastmcp.client.messages import MessageHandler
from stackemic import GET, BaseModel, Factory, Stack, Stackemic
from stackemic.adapters.cli import TyperAdapter
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.runtime import FactoryRefreshFailed
from stackemic.tooling.testing.helpers import LifespanTestClient
from typer.testing import CliRunner

pytestmark = pytest.mark.integration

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


class _ListChanges(MessageHandler):
    def __init__(self) -> None:
        super().__init__()
        self.tools = 0

    async def on_tool_list_changed(self, message) -> None:
        self.tools += 1


@pytest.fixture(autouse=True)
def _reset_catalog():
    CATALOG[:] = ["alpha"]
    yield
    CATALOG[:] = ["alpha"]


def _app():
    app = Stackemic(
        "refresh-runtime",
        factories=[Catalog],
        adapters=[StarletteAdapter(), FastMCPAdapter(), TyperAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    server = app.fastmcp.server("ops", endpoints="*", access="public")
    cli_app = app.typer.application("ops", endpoints="*")
    return app, server, cli_app


def _refresh(app):
    return asyncio.run(app.factories.refresh(Catalog))


def _tools(server) -> list[str]:
    async def names() -> list[str]:
        async with Client(server) as client:
            return sorted(tool.name for tool in await client.list_tools())

    return asyncio.run(names())


def _cli_exit_code(cli_app, slug: str) -> int:
    return CliRunner().invoke(cli_app, [f"{slug}item", "read"]).exit_code


def _http_status(client, slug: str) -> int:
    return client.get(f"/{slug}item/items/{slug}").status_code


def test_one_refresh_changes_every_interface() -> None:
    app, server, cli_app = _app()
    hash_before = app.config.hash

    with LifespanTestClient(app.app) as client:
        assert _http_status(client, "beta") == 404
        assert _tools(server) == ["alphaitem_read"]
        assert _cli_exit_code(cli_app, "beta") != 0

        CATALOG.append("beta")
        receipt = _refresh(app)

        assert receipt.changed is True
        assert _http_status(client, "beta") == 200
        assert _http_status(client, "alpha") == 200
        assert _tools(server) == ["alphaitem_read", "betaitem_read"]
        assert _cli_exit_code(cli_app, "beta") == 0
    assert app.factories.revision(Catalog).revision == 2
    assert app.config.hash != hash_before


def test_failed_refresh_changes_no_interface(monkeypatch: pytest.MonkeyPatch) -> None:
    app, server, cli_app = _app()
    config = app.config
    CATALOG.append("beta")

    def broken_load(self):
        raise RuntimeError("catalog unavailable")

    monkeypatch.setattr(Catalog, "load", broken_load)

    with LifespanTestClient(app.app) as client:
        with pytest.raises(FactoryRefreshFailed):
            _refresh(app)

        assert _http_status(client, "alpha") == 200
        assert _http_status(client, "beta") == 404
        assert _tools(server) == ["alphaitem_read"]
        assert _cli_exit_code(cli_app, "alpha") == 0
        assert _cli_exit_code(cli_app, "beta") != 0
    assert app.config is config
    assert app.factories.revision(Catalog).revision == 1


@pytest.mark.asyncio
async def test_unchanged_refresh_sends_no_notification() -> None:
    app, server, _cli_app = _app()
    handler = _ListChanges()

    # 2026-07-28 removes `ping` from the spec, so the SDK answers it as Method not
    # found before any handler runs. The handshake-era connection keeps the
    # liveness round trip this test uses as a barrier.
    async with Client(server, message_handler=handler, mode="legacy") as client:
        await client.list_tools()
        receipt = await app.factories.refresh(Catalog)
        await client.ping()

    assert receipt.changed is False
    assert handler.tools == 0
