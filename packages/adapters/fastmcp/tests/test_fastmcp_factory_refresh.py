# Factory source bindings such as data, entry and kind are injected by the Factory metaclass.
# ruff: noqa: F821

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastmcp import Client
from fastmcp.client.messages import MessageHandler
from stackemic import GET, BaseModel, Factory, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.runtime import FactoryRefreshFailed

CATALOG: list[str] = ["alpha"]
SCHEMA: list[str] = ["str"]


class Catalog(Factory, refreshable=True):
    def load(self):
        def entries(kind: str):
            if SCHEMA[0] != kind:
                return []
            return [SimpleNamespace(name=name.capitalize(), slug=name) for name in CATALOG]

        return SimpleNamespace(texts=entries("str"), numbers=entries("int"))

    for text in data.texts:

        class TextItem(Stack(BaseModel)):
            __name__ = f"{text.name}Item"

            @GET(f"items/{text.slug}", auth=False)
            def read(self) -> dict[str, str]:
                return {"count": "1"}

    for number in data.numbers:

        class NumberItem(Stack(BaseModel)):
            __name__ = f"{number.name}Item"

            @GET(f"items/{number.slug}", auth=False)
            def read(self) -> dict[str, int]:
                return {"count": 1}


class _Recorder(MessageHandler):
    def __init__(self) -> None:
        super().__init__()
        self.tool_list_changes = 0
        self.resource_list_changes = 0
        self.prompt_list_changes = 0

    async def on_tool_list_changed(self, message) -> None:
        self.tool_list_changes += 1

    async def on_resource_list_changed(self, message) -> None:
        self.resource_list_changes += 1

    async def on_prompt_list_changed(self, message) -> None:
        self.prompt_list_changes += 1


@pytest.fixture(autouse=True)
def _reset_catalog():
    CATALOG[:] = ["alpha"]
    SCHEMA[0] = "str"
    yield
    CATALOG[:] = ["alpha"]
    SCHEMA[0] = "str"


def _app():
    app = Stackemic(
        "mcp-refresh",
        factories=[Catalog],
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    return app, app.fastmcp.server("ops", endpoints="*", access="public")


async def _tool_names(server) -> list[str]:
    async with Client(server) as client:
        return sorted(tool.name for tool in await client.list_tools())


@pytest.mark.asyncio
async def test_refresh_adds_and_removes_one_tool() -> None:
    app, server = _app()
    assert await _tool_names(server) == ["alphaitem_read"]

    CATALOG.append("beta")
    await app.factories.refresh(Catalog)
    assert await _tool_names(server) == ["alphaitem_read", "betaitem_read"]

    CATALOG.remove("alpha")
    await app.factories.refresh(Catalog)
    assert await _tool_names(server) == ["betaitem_read"]


@pytest.mark.asyncio
async def test_refresh_keeps_the_server_credential() -> None:
    def issue(account: str | None) -> dict[str, str]:
        return {"Authorization": "Bearer x"}

    app, _server = _app()
    app.fastmcp.server(
        "own", endpoints="*", access="public", credential=issue, transports=("stdio",)
    )

    CATALOG.append("beta")
    await app.factories.refresh(Catalog)

    mounts = app.outputs["fastmcp"].runtime_mounts
    assert [m.credential for m in mounts if m.metadata["server"] == "own"] == [issue]


@pytest.mark.asyncio
async def test_connected_client_receives_tools_list_changed() -> None:
    app, server = _app()
    recorder = _Recorder()

    async with Client(server, message_handler=recorder, mode="legacy") as client:
        assert [tool.name for tool in await client.list_tools()] == ["alphaitem_read"]
        CATALOG.append("beta")
        await app.factories.refresh(Catalog)
        names = sorted(tool.name for tool in await client.list_tools())

    assert recorder.tool_list_changes == 1
    assert recorder.resource_list_changes == 0
    assert recorder.prompt_list_changes == 0
    assert names == ["alphaitem_read", "betaitem_read"]


@pytest.mark.asyncio
async def test_failed_refresh_keeps_the_previous_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    app, server = _app()

    def broken_load(self):
        raise RuntimeError("catalog unavailable")

    monkeypatch.setattr(Catalog, "load", broken_load)

    with pytest.raises(FactoryRefreshFailed):
        await app.factories.refresh(Catalog)

    assert await _tool_names(server) == ["alphaitem_read"]


@pytest.mark.asyncio
async def test_native_tool_collision_fails_the_refresh() -> None:
    app, server = _app()

    @server.tool(name="betaitem_read")
    def native() -> str:
        return "native"

    CATALOG.append("beta")
    with pytest.raises(FactoryRefreshFailed) as raised:
        await app.factories.refresh(Catalog)

    assert "Component already exists" in raised.value.reason
    assert await _tool_names(server) == ["alphaitem_read", "betaitem_read"]
    async with Client(server) as client:
        assert (await client.call_tool("betaitem_read", {})).data == "native"
        assert (await client.call_tool("alphaitem_read", {})).data == {"count": "1"}


@pytest.mark.asyncio
async def test_refresh_updates_generated_client_routes_and_metadata() -> None:
    app, server = _app()
    bundle = app.fastmcp._bundle
    before = tuple(bundle.generated_clients["ops"].routes)

    CATALOG.append("beta")
    receipt = await app.factories.refresh(Catalog)

    after = tuple(bundle.generated_clients["ops"].routes)
    assert set(after) == set(before) | set(receipt.added)
    assert set(bundle.metadata["servers"]["ops"]["routes"]) == set(after)
    assert set(app.outputs["fastmcp"].metadata["servers"]["ops"]["routes"]) == set(after)
    projected = {
        row.route_id
        for row in app.outputs["fastmcp"].projection.routes
        if row.metadata.get("server") == "ops"
    }
    assert projected == set(after)
    assert {
        managed.mapping.route_spec.id
        for managed in bundle.managed_components["ops"]
        if managed.mapping is not None
    } == set(after)


@pytest.mark.asyncio
async def test_tool_cache_is_cleared() -> None:
    app, server = _app()

    async with Client(server) as lister:
        await lister.list_tools()
        SCHEMA[0] = "int"
        await app.factories.refresh(Catalog)

        async with Client(server) as caller:
            result = await caller.call_tool("alphaitem_read", {})

    assert result.data == {"count": 1}


@pytest.mark.asyncio
async def test_the_server_finds_the_new_tool_by_name_and_not_the_removed_one() -> None:
    app, server = _app()

    SCHEMA[0] = "int"
    await app.factories.refresh(Catalog)
    listed = {tool.name: tool for tool in await server.list_tools()}
    assert await server.get_tool("alphaitem_read") is listed["alphaitem_read"]

    CATALOG[:] = ["beta"]
    await app.factories.refresh(Catalog)
    assert await server.get_tool("alphaitem_read") is None
    assert await server.get_tool("betaitem_read") is not None


class Base(Stack(BaseModel)):
    @GET("base", auth=False)
    def read(self) -> dict[str, str]:
        return {"base": "read"}

    @GET("base/other", auth=False)
    def other(self) -> dict[str, str]:
        return {"base": "other"}


STATIC: list[str] = ["one"]


class Static(Factory):
    def load(self):
        return SimpleNamespace(
            entries=[SimpleNamespace(name=name.capitalize(), slug=name) for name in STATIC]
        )

    for entry in data.entries:

        class StaticItem(Stack(BaseModel)):
            __name__ = f"{entry.name}Static"

            @GET(f"static/{entry.slug}", auth=False)
            def read(self) -> dict[str, str]:
                return {"static": "read"}


def _selected_app(*, stacks=(Base,), factories=(Catalog,)):
    app = Stackemic(
        "mcp-factory-selector",
        stacks=list(stacks),
        factories=list(factories),
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    return app, app.fastmcp.server("ops", endpoints=["Base.read", "Catalog.*"], access="public")


@pytest.mark.asyncio
async def test_factory_selector_publishes_authored_and_factory_tools() -> None:
    _app, server = _selected_app()

    assert await _tool_names(server) == ["alphaitem_read", "base_read"]


@pytest.mark.asyncio
async def test_factory_selector_follows_routes_that_a_refresh_adds_and_removes() -> None:
    app, server = _selected_app()
    recorder = _Recorder()

    async with Client(server, message_handler=recorder, mode="legacy") as client:
        CATALOG.extend(["beta", "gamma"])
        added = await app.factories.refresh(Catalog)
        after_add = sorted(tool.name for tool in await client.list_tools())

        CATALOG.remove("alpha")
        removed = await app.factories.refresh(Catalog)
        after_remove = sorted(tool.name for tool in await client.list_tools())

    assert len(added.added) == 2
    assert after_add == ["alphaitem_read", "base_read", "betaitem_read", "gammaitem_read"]
    assert len(removed.removed) == 1
    assert after_remove == ["base_read", "betaitem_read", "gammaitem_read"]
    assert recorder.tool_list_changes == 2


@pytest.mark.asyncio
async def test_factory_without_routes_selects_nothing_until_a_refresh_adds_them() -> None:
    CATALOG.clear()
    app, server = _selected_app()
    assert await _tool_names(server) == ["base_read"]

    CATALOG.append("beta")
    await app.factories.refresh(Catalog)

    assert await _tool_names(server) == ["base_read", "betaitem_read"]


@pytest.mark.asyncio
async def test_plain_factory_selector_selects_its_routes() -> None:
    app = Stackemic(
        "mcp-static-factory-selector",
        stacks=[Base],
        factories=[Static],
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    server = app.fastmcp.server("static", endpoints=["Static.*"], access="public")

    assert await _tool_names(server) == ["onestatic_read"]


def test_a_stack_and_a_factory_with_one_name_are_ambiguous() -> None:
    class Shared(Stack(BaseModel)):
        @GET("shared", auth=False)
        def read(self) -> dict[str, str]:
            return {}

    Shared.__name__ = "Catalog"

    with pytest.raises(ValueError) as raised:
        _selected_app(stacks=(Base, Shared))

    message = str(raised.value)
    assert "Ambiguous mcp surface 'ops' selector 'Catalog.*'" in message
    assert "Stack " in message
    assert f"Factory {Catalog.__module__}.Catalog" in message
