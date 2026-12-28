"""The current user, the memory cache and the MCP session state work in a worker."""

from __future__ import annotations

import importlib
import os
import sys
import textwrap
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from stackemic.adapters.sdk.lifespan import application_lifespan_for
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.runtime.workers.source import load_worker_pools

_SECRET = "worker-plugin-secret-of-32-bytes"

_APP = textwrap.dedent(
    """
    import os
    import time
    from pathlib import Path

    from sqlalchemy import ForeignKey
    from sqlalchemy.orm import relationship

    from stackemic import GET, POST, STREAM, BaseModel, Session, Stack, Stackemic
    from stackemic.adapters.fastmcp import FastMCPAdapter
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.databases import SQLite
    from stackemic.plugins.auth import Auth, AuthConfig, get_current_user
    from stackemic.plugins.auth.providers import JWTConfig
    from stackemic.plugins.caching import Cache, CacheEntry, InMemoryCache
    from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column

    HERE = Path(__file__).parent
    cache = Cache(backend=InMemoryCache())


    class Team(BaseModel):
        __tablename__ = "worker_plugin_teams"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)
        name: Mapped[str] = mapped_column(String)


    class User(BaseModel):
        __tablename__ = "worker_plugin_users"

        id: Mapped[str] = mapped_column(String, primary_key=True)
        is_active: Mapped[bool] = mapped_column(Boolean, default=True)
        team_id: Mapped[int] = mapped_column(ForeignKey("worker_plugin_teams.id"))
        team = relationship(Team)


    def shared() -> dict:
        entry = cache.backend.get("shared")
        if entry is None:
            cache.backend.set("shared", CacheEntry({"pid": os.getpid()}, time.time(), tags={"worker_plugin_cards"}))
            entry = cache.backend.get("shared")
        return dict(entry.value)


    class Card(Stack(BaseModel)):
        __tablename__ = "worker_plugin_cards"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

        @GET("me")
        def me(self) -> dict:
            user = self.current_user
            return {
                "same": user is get_current_user(),
                "team": user.team.name,
                "me": os.getpid(),
            }

        @GET("first", auth=False)
        def first(self) -> dict:
            return {**shared(), "me": os.getpid()}

        @GET("second", auth=False)
        def second(self) -> dict:
            return {**shared(), "me": os.getpid()}

        @GET("stats", auth=False)
        def stats(self) -> dict:
            return Card.get_cache_stats()

        @POST("", auth=False)
        def create(self) -> dict:
            Session.add(Card())
            return {}

        @POST("remember", auth=False)
        async def remember(self, value: str) -> dict:
            await self.mcp.session.state.set("value", value)
            return {"me": os.getpid()}

        @GET("recall", auth=False)
        async def recall(self) -> dict:
            state = self.mcp.session.state
            return {"value": await state.get("value"), "scope": state.scope, "me": os.getpid()}

        @GET("item/{card_id}", auth=False)
        def item(self, card_id: int) -> dict:
            return {"card_id": card_id}

        @STREAM
        @GET("counted", auth=False)
        async def counted(self):
            yield {"n": 0}
            yield {"n": 1}


    api = Stackemic(
        "plugin-probe",
        stacks=[Card, Stack(User), Stack(Team)],
        plugins=[Auth(AuthConfig(jwt=JWTConfig(secret_key="__SECRET__"), user_model=User)), cache],
        adapters=[StarletteAdapter(), FastMCPAdapter()],
        database=SQLite(str(HERE / "app.db")),
        mode="dev",
        prefix="/api",
        schema_management={"mode": "bootstrap"},
        seeds={Team: [{"id": 1, "name": "red"}], User: [{"id": "ada", "team_id": 1}]},
        seed_on_startup=True,
    )
    api.fastmcp.server(
        "default",
        endpoints={
            "Card.remember": {},
            "Card.recall": {},
            "Card.counted": {},
            "Card.item": {"resource": "stackemic://cards/{card_id}"},
        },
        access="public",
    )
    """
).replace("__SECRET__", _SECRET)

_WORKERS = textwrap.dedent(
    """
    from app import api

    api.workers.pool("one", endpoints=["Card.second"], processes=1)
    api.workers.pool(
        "two",
        endpoints=[
            "Card.me",
            "Card.first",
            "Card.stats",
            "Card.create",
            "Card.remember",
            "Card.recall",
            "Card.item",
        ],
        processes=1,
    )
    """
)


@pytest.fixture
def directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    # Each test loads the models again in one process, so each needs its own related tables.
    source = _APP.replace("worker_plugin_teams", f"worker_plugin_teams_{uuid.uuid4().hex}")
    source = source.replace("worker_plugin_users", f"worker_plugin_users_{uuid.uuid4().hex}")
    (tmp_path / "app.py").write_text(source, encoding="utf-8")
    (tmp_path / "workers.py").write_text(_WORKERS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "app", raising=False)
    yield tmp_path
    sys.modules.pop("app", None)


@asynccontextmanager
async def _serve(pooled: bool = True) -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    module = importlib.import_module("app")
    api = module.api
    async with application_lifespan_for(api).lifespan(api.app):
        if pooled:
            load_worker_pools(api)
            await api.workers.start()
        try:
            transport = httpx.ASGITransport(app=api.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://probe/api/worker_plugin_cards/"
            ) as client:
                yield module, client
        finally:
            await api.workers.stop()


async def test_the_current_user_crosses_as_one_object(directory: Path) -> None:
    token = JWTProvider(JWTConfig(secret_key=_SECRET)).create_access_token(
        {"sub": "ada"}, token_version=0
    )
    async with _serve() as (_module, client):
        me = await client.get("me", headers={"Authorization": f"Bearer {token}"})

    assert me.json() == {"same": True, "team": "red", "me": me.json()["me"]}
    assert me.json()["me"] != os.getpid()


async def test_the_memory_cache_lives_in_the_main_process(directory: Path) -> None:
    async with _serve() as (module, client):
        first = (await client.get("first")).json()
        second = (await client.get("second")).json()
        in_main = module.shared()
        stats = (await client.get("stats")).json()
        created = await client.post("http://probe/api/worker_plugin_cards")
        cleared = (await client.get("second")).json()

    assert created.status_code == 201, created.text
    assert first["me"] != second["me"]
    assert first["pid"] == second["pid"] == in_main["pid"] == first["me"]
    assert stats["backend"] == "InMemoryCache"
    assert stats["size"] == 1
    assert cleared["pid"] == second["me"]


@pytest.mark.parametrize("pooled", [False, True], ids=["main", "pool"])
async def test_mcp_session_state_resources_and_streams(directory: Path, pooled: bool) -> None:
    async with _serve(pooled) as (module, _client):
        async with module.api.mcp.client("default") as mcp:
            stored = await mcp.call_tool("card_remember", {"value": "kept"})
            recalled = await mcp.call_tool("card_recall", {})
            resource = await mcp.read_resource("stackemic://cards/7")
            counted = await mcp.call_tool("card_counted", {})

    assert (stored.structured_content["me"] != os.getpid()) is pooled
    assert recalled.structured_content["value"] == "kept"
    assert recalled.structured_content["scope"] == "process"
    assert resource[0].text.replace(" ", "") == '{"card_id":7}'
    assert counted.data == {"result": [{"n": 0}, {"n": 1}]}
