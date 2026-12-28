"""End-to-end proof of what a worker pool promises for identities, results, errors, and lost workers.

Each test starts the real server with ``stackemic run``. The first journeys run without a pool and
with a pool, and expect the same answers. The others show what only a pool can do.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider

from ._worker_server import WAIT_SECONDS, WorkerServer, served

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals"),
]

_SECRET = "e2e-guarantees-secret-of-32-bytes"

_APP = """
import asyncio
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from pydantic import BaseModel as Schema
from sqlalchemy import ForeignKey, event
from sqlalchemy.orm import relationship

from stackemic import (
    DELETE,
    GET,
    POST,
    STREAM,
    BaseModel,
    Factory,
    Session,
    Stack,
    Stackemic,
)
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.errors import NotFoundError, RateLimitError
from stackemic.core.execution.policies import PolicyPlugin
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder, Embeddings
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.providers import JWTConfig
from stackemic.plugins.idempotency import Idempotency
from stackemic.plugins.ratelimit import RateLimit
from stackemic.schema import Boolean, Integer, Mapped, String, mapped_column
from stackemic.workers import current_worker

HERE = Path(__file__).parent


def record(name: str, value: object) -> None:
    with (HERE / name).open("a") as log:
        log.write(f"{os.getpid()} {value}\\n")


def hold(name: str) -> None:
    record("holding", name)
    while not (HERE / name).exists():
        time.sleep(0.02)


class Model(DeterministicEmbedder):
    def embed(self, texts):
        if "fail" in texts[0]:
            raise RuntimeError("the model failed")
        if "block" in texts[0]:
            time.sleep(1.5)
        return super().embed(texts)


class Source(SimpleNamespace):
    def __setstate__(self, state) -> None:
        if state["slug"] == "torn" and current_worker() is not None:
            raise ValueError("this worker cannot read the revision")
        self.__dict__.update(state)


def read_in_worker_only() -> str:
    if current_worker() is None:
        raise ValueError("not for the main process")
    return "read"


class OneSided:
    def __reduce__(self) -> tuple:
        return read_in_worker_only, ()


class DomainError(Exception):
    code = "refused"


class Public(Schema):
    pid: int


class Team(BaseModel):
    __tablename__ = "teams"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)


class User(BaseModel):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    team = relationship(Team)


class Catalog(Factory, refreshable=True):
    def load(self):
        path = HERE / "catalog.json"
        names = json.loads(path.read_text()) if path.exists() else ["alpha"]
        return SimpleNamespace(
            entries=[Source(slug=name, name=name.capitalize()) for name in names]
        )

    for entry in data.entries:

        class Entry(Stack(BaseModel)):
            __name__ = f"{entry.name}Entry"

            @GET(f"entries/{entry.slug}", auth=False)
            def read(self) -> dict:
                return {"entry": entry.slug, "pid": os.getpid()}


def add(text: str) -> None:
    Session.add(Item(text=text))
    Session.flush()


class Item(Stack(BaseModel)):
    __tablename__ = "items"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(String)

    @GET("me")
    def me(self) -> dict:
        record("ran", "me")
        return {"id": self.current_user.id, "team": self.current_user.team.name, "pid": os.getpid()}

    @GET("where", auth=False)
    async def where(self) -> dict:
        worker = current_worker()
        name = None if worker is None else f"{worker.pool} {worker.index}"
        return {"worker": name, "pid": os.getpid()}

    @GET("public", auth=False)
    def public(self) -> Public:
        return Public(pid=os.getpid())

    @DELETE("{item_id}", auth=False)
    def remove(self, item_id: int) -> None:
        add(f"removed {item_id}")

    @POST("add", auth=False)
    def add(self, text: str) -> dict:
        add(text)
        return {"pid": os.getpid()}

    @POST("mapped", auth=False)
    def mapped(self, text: str) -> dict:
        add(text)
        raise DomainError("Refused.")

    @POST("broken", auth=False)
    def broken(self, text: str) -> dict:
        add(text)
        raise RuntimeError("private detail")

    @POST("vetoed", auth=False)
    def vetoed(self, text: str, veto: bool) -> dict:
        add(text)
        return {"pid": os.getpid()}

    @GET("limited", rate_limit="2/minute", auth=False)
    def limited(self) -> dict:
        record("ran", "limited")
        return {}

    @POST("embed", auth=False)
    async def embed(self, text: str) -> dict:
        return {"size": len(await Embeddings("semantic").query(text))}

    @POST("embed_soon", resilience={"timeout_seconds": 0.5}, auth=False)
    async def embed_soon(self, text: str) -> dict:
        add(text)
        return {"size": len(await Embeddings("semantic").query(text))}

    @POST("audited", auth=False)
    def audited(self) -> dict:
        self.audit.log_create("items", 7)
        return {"seen": [entry.record_id for entry in api.audit.get_entries()]}

    @POST("emit", auth=False)
    async def emit(self) -> dict:
        return {"results": await self.events.emit("asked", "e"), "pid": os.getpid()}

    @POST("remember", auth=False)
    async def remember(self, value: str) -> dict:
        await self.mcp.session.state.set("value", value)
        return {"pid": os.getpid()}

    @GET("recall", auth=False)
    async def recall(self) -> dict:
        return {"value": await self.mcp.session.state.get("value"), "pid": os.getpid()}

    @GET("card/{number}", auth=False)
    def card(self, number: int) -> dict:
        return {"number": number}

    @STREAM
    @GET("items/{fault}", auth=False)
    def stream(self, fault: str):
        yield {"n": 1}
        if fault == "late":
            raise NotFoundError("The stream broke.")
        if fault == "crash":
            os._exit(3)
        yield {"n": 2}

    @STREAM
    @GET("early", auth=False)
    def early(self):
        raise NotFoundError("No such stream.")

    @GET("live", auth=False)
    def live_page(self) -> dict:
        self.live.subscribe(["news"])
        return {}

    @GET("listening", auth=False)
    def listening(self) -> dict:
        self.events.subscribe("asked", print)
        return {}

    @GET("watching", auth=False)
    def watching(self) -> dict:
        return {"watchers": str(self.watchers)}

    @GET("refreshing", auth=False)
    async def refreshing(self) -> dict:
        await self.factories.refresh(Catalog)
        return {}

    @GET("lock", auth=False)
    def lock(self) -> dict:
        return {"value": threading.Lock()}

    @GET("one_sided", auth=False)
    def one_sided(self) -> dict:
        return {"value": OneSided()}

    @GET("seen", auth=False)
    def seen(self, word: str) -> dict:
        request = self.request
        return {
            "method": request.method,
            "path": request.url.path,
            "header": request.headers["X-Word"],
            "client": request.client.host,
            "word": word,
        }

    @STREAM
    @GET("guarded")
    def guarded(self):
        record("ran", "guarded")
        yield {"n": 1}

    @STREAM
    @GET("vetoed_stream", auth=False)
    def vetoed_stream(self, veto: bool):
        yield {"n": 1}

    @STREAM
    @GET("queued", auth=False, autostart="jobs")
    async def queued(self):
        try:
            for number in range(1000):
                yield {"n": number, "jobs": self.jobs is not None}
                await asyncio.sleep(0.01)
        finally:
            record("queued", "closed")

    @STREAM
    @GET("stuck", auth=False, resilience={"timeout_seconds": 0.5})
    async def stuck(self):
        await asyncio.sleep(60)
        return iter([])

    @GET("closure", auth=False)
    def closure(self) -> dict:
        return {"value": lambda: None}

    @GET("settings", watcher="settings.json", auth=False)
    def settings(self) -> dict:
        return {"settings": self.watcher.current, "pid": os.getpid()}

    @POST("lose", auth=False)
    def lose(self, text: str, crash: str) -> dict:
        add(text)
        if crash == "during":
            os._exit(3)
        if crash == "explicit":
            Session.commit()
            os._exit(3)
        event.listen(Session.get(), crash, lambda _session: os._exit(3))
        return {}

    @POST("once", idempotency={"scope": "application"}, auth=False)
    def once(self, text: str, crash: str) -> dict:
        add(text)
        if not (HERE / "crashed").exists():
            (HERE / "crashed").touch()
            event.listen(Session.get(), crash, lambda _session: os._exit(3))
        return {"text": text}

    @GET("hold", auth=False, resilience={"timeout_seconds": 8})
    def hold(self, name: str) -> dict:
        hold(name)
        return {}

    @GET("brief", resilience={"timeout_seconds": 0.5}, auth=False)
    def brief(self) -> dict:
        record("ran", "brief")
        return {}


class Desk(Stack(BaseModel)):
    # These endpoints are in no pool.

    @GET("ready", auth=False)
    def ready(self) -> dict:
        return {}

    @GET("through", auth=False)
    async def through(self) -> dict:
        return await api.astack(Item).where()

    @POST("listen", auth=False)
    def listen(self) -> dict:
        api.events.subscribe("asked", lambda _payload: os.getpid())
        return {}

    @GET("audit", auth=False)
    def audit_log(self) -> dict:
        return {"seen": [entry.record_id for entry in api.audit.get_entries()]}

    @POST("refresh", auth=False)
    async def refresh(self) -> dict:
        receipt = await api.factories.refresh(Catalog)
        paths = {route.path.rsplit("/", 1)[-1]: route.path for route in api.config.iter_routes()}
        return {"changed": receipt.changed, "paths": paths}

    @GET("pools", auth=False)
    def pools(self) -> dict:
        return api.workers.snapshot()


class Veto(PolicyPlugin):
    name = "veto"

    def after(self, context, config):
        if context.payload.get("veto"):
            record("vetoed", "by the last policy")
            raise NotFoundError("The last policy refused.")


calls = []


def limiter(route_spec, request, limit):
    calls.append(route_spec.id)
    if len(calls) > 2:
        raise RateLimitError("Too many calls.")
    return {"X-RateLimit-Remaining": str(2 - len(calls))}


api = Stackemic(
    "worker-guarantees-e2e",
    stacks=[Item, Desk, Stack(User), Stack(Team)],
    factories=[Catalog],
    prefix="/api",
    mode="dev",
    jobs={},
    debug_errors=False,
    project_root=HERE,
    database=SQLite(str(HERE / "app.db"), busy_timeout_seconds=0.5),
    schema_management={"mode": "bootstrap"},
    adapters=[StarletteAdapter(), FastMCPAdapter()],
    plugins=[
        Auth(AuthConfig(jwt=JWTConfig(secret_key="__SECRET__"), user_model=User)),
        Idempotency(),
        RateLimit(limiter=limiter),
    ],
    embeddings={"semantic": Model(8)},
    error_mappings={DomainError: {"status": 422}},
    policy_plugins=[Veto()],
    policy_defaults={"veto": {"enabled": True}},
    shutdown_timeout_seconds=1.0,
    seeds={Team: [{"id": 1, "name": "red"}], User: [{"id": "ada", "team_id": 1}, {"id": "bob", "team_id": 1}]},
    seed_on_startup=True,
)
api.fastmcp.server(
    "default",
    endpoints={
        "Item.remember": {},
        "Item.recall": {},
        "Item.stream": {},
        "Item.broken": {},
        "Item.card": {"resource": "items://cards/{number}"},
    },
    access="public",
    transports=("streamable-http",),
)
app = api.app
""".replace("__SECRET__", _SECRET)

_WORKERS = """
from app import api

api.workers.pool("items", endpoints=["Item.*", "Catalog.*"], processes=1)
"""


class _Server(WorkerServer):
    ready_path = "/api/desk/ready"
    secrets = (_SECRET,)

    def __init__(self, directory: Path, workers: str | None = _WORKERS) -> None:
        (directory / "settings.json").write_text('{"color": "blue"}', encoding="utf-8")
        super().__init__(directory, _APP, workers)

    def mcp(self, user: str) -> Client[Any]:
        url = f"http://127.0.0.1:{self.port}/mcp/default"
        headers = {"authorization": f"Bearer {_token(user)}"}
        return Client(StreamableHttpTransport(url, headers=headers), timeout=WAIT_SECONDS)

    def items(self, prefix: str) -> list[str]:
        return self.rows("SELECT text FROM items WHERE text LIKE ? ORDER BY id", f"{prefix}%")

    async def refresh(self, client: httpx.AsyncClient, *names: str) -> dict[str, str]:
        """Give the Factory other data, and return the path of each endpoint by its last part."""

        (self.directory / "catalog.json").write_text(json.dumps(names), encoding="utf-8")
        answer = await client.post("/desk/refresh")
        assert answer.json()["changed"], answer.text
        return dict(answer.json()["paths"])

    async def restarted(self, client: httpx.AsyncClient, times: int) -> None:
        """Wait until the pool replaced its worker ``times`` times."""

        async with asyncio.timeout(WAIT_SECONDS):
            while (await client.get("/desk/pools")).json()["items"]["restarted_total"] < times:
                await asyncio.sleep(0.05)


@pytest.fixture(scope="module", params=[None, _WORKERS], ids=["main", "pool"])
def server(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[_Server]:
    """One server for all the journeys of a mode, so each journey uses its own texts."""

    yield from served(_Server(tmp_path_factory.mktemp("guarantees"), request.param))


@pytest.fixture
def pooled(tmp_path: Path) -> Iterator[_Server]:
    yield from served(_Server(tmp_path))


def _token(user: str) -> str:
    provider = JWTProvider(JWTConfig(secret_key=_SECRET))
    return provider.create_access_token({"sub": user}, token_version=0)


def _failure(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["detail"]["code"]


async def test_the_user_of_the_caller_reaches_the_endpoint(server: _Server) -> None:
    token = _token("ada")
    async with server.client() as client:
        nobody = await client.get("/items/me")
        forged = await client.get("/items/me", headers={"authorization": f"Bearer {token}x"})
        assert server.lines("ran").count("me") == 0
        known = await client.get("/items/me", headers={"authorization": f"Bearer {token}"})

    assert [nobody.status_code, forged.status_code] == [403, 403]
    assert (known.json()["id"], known.json()["team"]) == ("ada", "red")
    server.is_worker(known.json()["pid"])
    assert [line.split()[1] for line in server.lines("ran") if line.endswith("me")] == ["me"]


async def test_results_keep_their_form(server: _Server) -> None:
    async with server.client() as client:
        where = (await client.get("/items/where")).json()
        through = (await client.get("/desk/through")).json()
        public = (await client.get("/items/public")).json()
        removed = await client.delete("/items/41")

    assert where["worker"] == ("items 0" if server.pooled else None)
    server.is_worker(where["pid"])
    # A call from an endpoint of the main process stays there.
    assert through == {"worker": None, "pid": server.process.pid}
    assert public == {"pid": where["pid"]}
    assert (removed.status_code, removed.content) == (204, b"")
    assert server.items("removed") == ["removed 41"]


async def test_errors_keep_their_form_and_store_nothing(server: _Server) -> None:
    async with server.client() as client:
        invalid = await client.post("/items/add", json={"text": {"not": "a text"}})
        mapped = await client.post("/items/mapped", json={"text": "error mapped"})
        broken = await client.post("/items/broken", json={"text": "error broken"})
        vetoed = await client.post("/items/vetoed", json={"text": "error veto", "veto": True})
        passed = await client.post("/items/vetoed", json={"text": "error none", "veto": False})

    assert invalid.status_code == 422
    assert _failure(mapped) == (422, "refused")
    assert broken.status_code == 500
    assert "private detail" not in broken.text
    assert "private detail" in server.output()
    assert vetoed.json()["detail"]["message"] == "The last policy refused."
    # The policies after the method run in the main process.
    assert server.lines("vetoed") == [f"{server.process.pid} by the last policy"]
    assert passed.status_code == 201
    assert server.items("error") == ["error none"]


async def test_a_locked_database_refuses_the_write(server: _Server) -> None:
    async with server.client() as client:
        with closing(sqlite3.connect(server.directory / "app.db")) as other:
            other.execute("BEGIN IMMEDIATE")
            locked = await client.post("/items/add", json={"text": "locked first"})
            other.rollback()
        free = await client.post("/items/add", json={"text": "locked second"})

    assert _failure(locked) == (503, "database_busy")
    assert free.status_code == 201
    assert server.items("locked") == ["locked second"]


async def test_the_rate_limit_counts_every_call_once(server: _Server) -> None:
    async with server.client() as client:
        answers = [await client.get("/items/limited") for _ in range(3)]

    assert [answer.status_code for answer in answers] == [200, 200, 429]
    assert [answer.headers["x-ratelimit-remaining"] for answer in answers[:2]] == ["1", "0"]
    assert sum(line.endswith("limited") for line in server.lines("ran")) == 2


async def test_embedding_failures_and_deadlines(server: _Server) -> None:
    async with server.client() as client:
        failed = await client.post("/items/embed", json={"text": "fail"})
        late = await client.post("/items/embed_soon", json={"text": "block"})
        after = await client.post("/items/embed", json={"text": "fine"})

    assert failed.status_code == 500 and "the model failed" not in failed.text
    assert "the model failed" in server.output()
    assert _failure(late) == (503, "request_timeout")
    assert after.json() == {"size": 8}
    assert server.items("block") == []


async def test_audit_entries_and_late_handlers_are_shared(server: _Server) -> None:
    async with server.client() as client:
        logged = (await client.post("/items/audited")).json()
        seen = (await client.get("/desk/audit")).json()
        quiet = (await client.post("/items/emit")).json()
        await client.post("/desk/listen")
        heard = (await client.post("/items/emit")).json()

    assert logged == seen == {"seen": [7]}
    assert quiet["results"] == []
    assert heard["results"] == [server.process.pid]
    server.is_worker(heard["pid"])


async def test_an_mcp_client_keeps_its_session(server: _Server) -> None:
    async with (
        asyncio.timeout(WAIT_SECONDS),
        server.mcp("ada") as first,
        server.mcp("bob") as second,
    ):
        await first.call_tool("item_remember", {"value": "one"})
        stored = await second.call_tool("item_remember", {"value": "two"})
        recalled = [await mcp.call_tool("item_recall", {}) for mcp in (first, second)]
        card = await first.read_resource("items://cards/7")
        listed = await first.call_tool("item_stream", {"fault": "none"})
        late = await first.call_tool("item_stream", {"fault": "late"}, raise_on_error=False)
        broken = await first.call_tool("item_broken", {"text": "mcp"}, raise_on_error=False)

    server.is_worker(stored.structured_content["pid"])
    assert [answer.structured_content["value"] for answer in recalled] == ["one", "two"]
    assert json.loads(card[0].text) == {"number": 7}
    assert listed.data == {"result": [{"n": 1}, {"n": 2}]}
    assert late.is_error and broken.is_error
    assert "private detail" not in str(broken.content)
    assert server.items("mcp") == []


async def test_stream_errors_before_and_after_the_first_item(server: _Server) -> None:
    async with server.client() as client:
        early = await client.get("/items/early")
        late = await client.get("/items/items/late")
        whole = await client.get("/items/items/none")

    assert (early.status_code, early.json()["detail"]["message"]) == (404, "No such stream.")
    assert late.status_code == 200
    assert late.text.count('"n"') == 1 and "The stream broke." in late.text
    assert whole.text.count('"n"') == 2 and "error" not in whole.text


async def test_the_request_reaches_the_endpoint(server: _Server) -> None:
    async with server.client(**{"x-word": "header"}) as client:
        seen = await client.get("/items/seen", params={"word": "query"})

    assert seen.json() == {
        "method": "GET",
        "path": "/api/items/seen",
        "header": "header",
        "client": "127.0.0.1",
        "word": "query",
    }


async def test_a_stream_passes_every_check_before_its_first_item(server: _Server) -> None:
    async with server.client() as client:
        refused = await client.get("/items/guarded")
        vetoed = await client.get("/items/vetoed_stream", params={"veto": True})
        passed = await client.get("/items/vetoed_stream", params={"veto": False})
        stuck = await client.get("/items/stuck")
        # A generator on the event loop, with a service, whose reader leaves.
        async with client.stream("GET", "/items/queued") as stream:
            async for line in stream.aiter_lines():
                if line.startswith("data:"):
                    assert json.loads(line.removeprefix("data:")) == {"n": 0, "jobs": True}
                    break
        await server.until("queued", "closed")
        after = await client.get("/items/where")

    assert refused.status_code == 403
    assert not any(line.endswith("guarded") for line in server.lines("ran"))
    assert vetoed.json()["detail"]["message"] == "The last policy refused."
    assert passed.text.count('"n"') == 1
    assert _failure(stuck) == (503, "request_timeout")
    assert after.status_code == 200


async def test_a_factory_refresh_changes_the_endpoints(server: _Server) -> None:
    async with server.client() as client:

        async def refresh(*names: str) -> dict[str, str]:
            return await server.refresh(client, *names)

        both = await refresh("alpha", "beta")
        origin = f"http://127.0.0.1:{server.port}"
        added = await client.get(origin + both["beta"])
        kept = await client.get(origin + both["alpha"])
        await refresh("beta")
        gone = await client.get(origin + both["alpha"])

    assert added.json()["entry"] == "beta"
    assert added.json()["pid"] == kept.json()["pid"]
    server.is_worker(added.json()["pid"])
    assert gone.status_code == 404


async def test_services_of_the_main_process_are_refused(pooled: _Server) -> None:
    async with pooled.client() as client:
        before = (await client.get("/items/where")).json()["pid"]
        for path in ("live", "listening", "watching", "refreshing"):
            assert _failure(await client.get(f"/items/{path}")) == (500, "unavailable_in_worker")
        for path in ("lock", "closure", "one_sided"):
            refused = await client.get(f"/items/{path}")
            assert _failure(refused) == (500, "worker_value_not_transferable")
            assert f"Item.{path}" in refused.json()["detail"]["message"]
        settings = (await client.get("/items/settings")).json()
        after = (await client.get("/items/where")).json()["pid"]

    # A selector with a star leaves an endpoint with a watched file in the main process.
    assert settings == {"settings": {"color": "blue"}, "pid": pooled.process.pid}
    assert "run in the main process" in pooled.output()
    assert "Open streams can hold every worker" in pooled.output()
    assert after == before


@pytest.mark.parametrize(
    ("crash", "failure", "stored"),
    [
        ("during", (503, "worker_crashed"), []),
        ("before_commit", (500, "worker_outcome_unknown"), []),
        ("after_commit", (500, "worker_outcome_unknown"), ["lost"]),
        ("explicit", (500, "worker_outcome_unknown"), ["lost"]),
    ],
)
async def test_a_lost_worker_says_what_is_known(
    pooled: _Server, crash: str, failure: tuple[int, str], stored: list[str]
) -> None:
    async with pooled.client() as client:
        before = (await client.get("/items/where")).json()["pid"]
        lost = await client.post("/items/lose", json={"text": "lost", "crash": crash})
        after = await client.get("/items/where")
        await pooled.restarted(client, 1)

    assert _failure(lost) == failure
    assert after.json()["pid"] not in {before, pooled.process.pid}
    assert pooled.items("lost") == stored


@pytest.mark.parametrize("crash", ["before_commit", "after_commit"])
async def test_a_retry_after_an_unknown_outcome_writes_one_row(pooled: _Server, crash: str) -> None:
    async with pooled.client(**{"idempotency-key": "retry"}) as client:
        body = {"text": "once", "crash": crash}
        lost = await client.post("/items/once", json=body)
        retried = await client.post("/items/once", json=body)

    assert _failure(lost) == (500, "worker_outcome_unknown")
    assert (retried.status_code, retried.json()) == (201, {"text": "once"})
    assert pooled.items("once") == ["once"]


async def test_a_crash_ends_the_stream_with_an_error(pooled: _Server) -> None:
    async with pooled.client() as client:
        crashed = await client.get("/items/items/crash")
        after = await client.get("/items/where")

    assert crashed.status_code == 200
    assert crashed.text.count('"n"') == 1 and "worker_crashed" in crashed.text
    assert after.status_code == 200


async def test_a_caller_that_leaves_keeps_its_worker_until_the_end(pooled: _Server) -> None:
    async with pooled.client() as client:
        before = (await client.get("/items/where")).json()["pid"]
        with pytest.raises(httpx.ReadTimeout):
            await client.get("/items/hold", params={"name": "leave"}, timeout=0.5)
        # The deadline of this call passes while it waits for the only worker.
        waited = await client.get("/items/brief")
        assert "brief" not in str(pooled.lines("ran"))
        (pooled.directory / "leave").touch()
        after = (await client.get("/items/where")).json()["pid"]
        assert (await client.get("/items/brief")).status_code == 200

    assert _failure(waited) == (503, "worker_pool_busy")
    assert after == before


async def test_a_worker_that_cannot_start_again_is_tried_until_it_can(pooled: _Server) -> None:
    source = pooled.directory / "app.py"
    text = source.read_text(encoding="utf-8")
    async with pooled.client() as client:
        source.write_text("raise RuntimeError('half an edit')\n", encoding="utf-8")
        await client.post("/items/lose", json={"text": "lost", "crash": "during"})
        async with asyncio.timeout(WAIT_SECONDS):
            while "half an edit" not in pooled.output():
                await asyncio.sleep(0.05)
        refused = await client.get("/items/brief")
        main = await client.get("/desk/ready")
        source.write_text(text, encoding="utf-8")
        await pooled.restarted(client, 1)
        healed = await client.get("/items/where")

    assert _failure(refused) == (503, "worker_pool_busy")
    assert main.status_code == 200
    assert healed.json()["pid"] != pooled.process.pid
    assert os.path.exists(pooled.directory / "app.db")


async def test_a_worker_that_cannot_follow_a_refresh_is_replaced(pooled: _Server) -> None:
    async with pooled.client() as client:
        origin = f"http://127.0.0.1:{pooled.port}"
        paths = await pooled.refresh(client, "alpha", "torn")
        failed = await client.get(origin + paths["alpha"])
        await pooled.restarted(client, 1)
        paths = await pooled.refresh(client, "alpha", "beta")
        healed = await client.get(origin + paths["alpha"])

    assert failed.status_code == 500 and "cannot read the revision" not in failed.text
    assert healed.json()["entry"] == "alpha"
    pooled.is_worker(healed.json()["pid"])


async def test_a_refresh_keeps_the_pools_that_still_have_endpoints(tmp_path: Path) -> None:
    workers = """
from app import api

api.workers.pool("named", endpoints=["AlphaEntry.read", "Item.where"], processes=1)
api.workers.pool("rest", endpoints=["BetaEntry.*"], processes=1)
"""
    (tmp_path / "catalog.json").write_text('["alpha", "beta"]', encoding="utf-8")
    for server in served(_Server(tmp_path, workers)):
        async with server.client() as client:
            paths = await server.refresh(client, "beta")
            beta = await client.get(f"http://127.0.0.1:{server.port}{paths['beta']}")
            where = await client.get("/items/where")

        assert where.json()["worker"] == "named 0"
        server.is_worker(beta.json()["pid"])
        assert beta.json()["pid"] != where.json()["pid"]
        assert "has no endpoint for 'AlphaEntry.read'" in server.output()


async def test_a_stop_finishes_the_calls_that_wait_for_a_worker(pooled: _Server) -> None:
    async with pooled.client() as client, asyncio.timeout(WAIT_SECONDS):
        running = asyncio.create_task(client.get("/items/hold", params={"name": "never"}))
        await pooled.until("holding", "never")
        waiting = asyncio.create_task(client.post("/items/add", json={"text": "waiting"}))
        while (await client.get("/desk/pools")).json()["items"]["queued"] == 0:
            await asyncio.sleep(0.02)
        await asyncio.to_thread(pooled.stop)
        ended, finished = await asyncio.gather(running, waiting)

    assert _failure(ended) == (503, "request_timeout")
    assert finished.status_code == 201
    assert pooled.items("waiting") == ["waiting"]
