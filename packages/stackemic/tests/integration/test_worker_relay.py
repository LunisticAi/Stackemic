"""A write in a worker reaches the live feed, the change hooks and the jobs of the main process."""

from __future__ import annotations

import asyncio
import importlib
import os
import sqlite3
import sys
import textwrap
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from stackemic import JobsConfig
from stackemic.adapters.sdk.lifespan import application_lifespan_for
from stackemic.mesh import LocalNetwork, NodeCapacity, ResourceSample
from stackemic.runtime.application_service.cli_workers import CliRequest, CliWorkerPool
from stackemic.runtime.network.runtime import NetworkRuntime
from stackemic.runtime.workers.relay import MainRelay
from stackemic.runtime.workers.source import ApplicationSource, load_worker_pools
from stackemic.runtime.workers.wire import WorkerCodec

from ._network_helpers import make_app, make_network

_APP = textwrap.dedent(
    """
    import os
    from pathlib import Path

    from stackemic import POST, BaseModel, JobsConfig, Session, Stack, Stackemic, job
    from stackemic.adapters.cli import TyperAdapter
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.core.errors import NotFoundError
    from stackemic.databases import SQLite
    from stackemic.plugins.sdk.contribution import ChangeHook, PluginContribution
    from stackemic.schema import Integer, Mapped, String, mapped_column

    HERE = Path(__file__).parent
    HOOKED = []


    def record(name: str, value: object) -> None:
        with (HERE / name).open("a") as log:
            log.write(f"{os.getpid()} {value}\\n")


    class Hooks:
        name = "hooks"

        def build(self, ctx):
            return PluginContribution(
                on_change=(ChangeHook(lambda change: record("hooks", change.table)),)
            )


    class Note(Stack(BaseModel)):
        __tablename__ = "notes"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)
        text: Mapped[str] = mapped_column(String)

        @POST("")
        def create(self, text: str, fail: bool = False) -> dict:
            Session.add(Note(text=text))
            Session.flush()
            if fail:
                raise NotFoundError("Undone.")
            return {"text": text}

        @POST("announce")
        def announce(self, text: str) -> dict:
            self.live.publish("news", data={"text": text})
            return {}

        @POST("later", autostart="jobs")
        def later(self, text: str) -> dict:
            return {"job": self.jobs.enqueue(Note.deliver, {"text": text}, idempotency_key=text).id}

        @POST("unstarted")
        def unstarted(self, text: str) -> dict:
            return {"job": self.jobs.enqueue(Note.deliver, {"text": text}, idempotency_key=text).id}

        @POST("emit")
        async def emit(self, name: str) -> dict:
            return {"results": await self.events.emit(name, name), "me": os.getpid()}

        @POST("watch")
        def watch(self) -> dict:
            self.events.subscribe("late", print)
            return {}

        @POST("audit")
        def audit(self) -> dict:
            self.audit.log_create("notes", 7)
            return {"seen": [str(entry.record_id) for entry in api.audit.get_entries()]}

        @job
        async def deliver(self, text) -> None:
            record("delivered", text)


    api = Stackemic(
        "relay-probe",
        stacks=[Note],
        plugins=[Hooks()],
        adapters=[StarletteAdapter(), TyperAdapter()],
        database=SQLite(str(HERE / "app.db")),
        mode="dev",
        prefix="/api",
        policy_defaults={"auth": {"enabled": False}},
        schema_management={"mode": "bootstrap"},
        jobs=JobsConfig(poll_interval_seconds=30),
    )
    api.typer.application("ops", endpoints="*")


    @api.events.on("declared")
    def declared(payload) -> int:
        Session.add(Note(text="from handler"))
        record("handled", "declared")
        return os.getpid()
    """
)

_WORKERS = textwrap.dedent(
    """
    from app import api

    api.workers.pool("notes", endpoints=["Note.*"], processes=1)
    """
)


def test_a_routed_job_of_a_worker_is_counted_in_the_main_process() -> None:
    sent: list[tuple[Any, ...]] = []
    counted: list[bool] = []
    worker = object.__new__(NetworkRuntime)
    worker.relay_to(lambda *frame: sent.append(frame))
    worker.queued_changed(new_work=True)
    main = SimpleNamespace(
        network=SimpleNamespace(queued_changed=lambda *, new_work: counted.append(new_work))
    )
    MainRelay(main, None, None).handle("notify", (sent[0][0], sent[0][1:]))

    assert counted == [True]


def _node(tmp_path: Path) -> NetworkRuntime:
    """The network of an application with 8 CPUs that pulls a queue; it is not started."""

    name = uuid.uuid4().hex
    network = make_network(
        LocalNetwork(),
        roles=("runner",),
        queues=("work",),
        job_permissions=("client",),
        capacity=NodeCapacity(max_cpus=8, max_memory_bytes=1024**3, sample=ResourceSample),
    )
    (tmp_path / name).mkdir()
    return make_app(tmp_path / name, name, network=network, jobs=JobsConfig()).network


def _main_and_worker(tmp_path: Path) -> tuple[NetworkRuntime, NetworkRuntime, MainRelay]:
    """Two copies of one network; the frames of the worker pass through the codec of the line."""

    main, worker = _node(tmp_path), _node(tmp_path)
    relay = MainRelay(SimpleNamespace(network=main), None, None)
    codec = WorkerCodec(main.app)
    worker.relay_to(
        lambda operation, *args: relay.handle(
            "notify", codec.decode(codec.encode((operation, args)))
        )
    )
    return main, worker, relay


def test_a_worker_reserves_the_capacity_of_the_main_process(tmp_path: Path) -> None:
    main, worker, relay = _main_and_worker(tmp_path)
    with worker.api.capacity.reserve(cpus=2):
        assert main.ledger.current().cpus_free == 6
        with worker.api.capacity.reserve(cpus=1):
            assert main.ledger.current().cpus_free == 5
        assert main.ledger.current().cpus_free == 6
    assert main.ledger.current().cpus_free == 8


def test_a_worker_that_ends_frees_the_capacity_that_it_reserved(tmp_path: Path) -> None:
    main, worker, relay = _main_and_worker(tmp_path)
    with main.api.capacity.reserve(cpus=1):
        held = worker.api.capacity.reserve(cpus=2)
        held.__enter__()
        assert main.ledger.current().cpus_free == 5
        relay.close()
        assert main.ledger.current().cpus_free == 7


def load() -> Any:
    return importlib.import_module("app").api


@pytest.fixture
def directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    (tmp_path / "app.py").write_text(_APP, encoding="utf-8")
    (tmp_path / "workers.py").write_text(_WORKERS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "app", raising=False)
    yield tmp_path
    sys.modules.pop("app", None)


def _lines(path: Path) -> list[str]:
    return path.read_text().splitlines() if path.exists() else []


async def _next(subscription: Any) -> Any:
    async with asyncio.timeout(10):
        while True:
            event = await anext(subscription)
            if event.kind == "event":
                return event


@asynccontextmanager
async def _serve() -> AsyncIterator[tuple[Any, httpx.AsyncClient]]:
    api = load()
    async with application_lifespan_for(api).lifespan(api.app):
        load_worker_pools(api)
        await api.workers.start()
        try:
            transport = httpx.ASGITransport(app=api.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://probe") as client:
                yield api, client
        finally:
            await api.workers.stop()


async def test_a_cli_write_reaches_the_main_process(directory: Path) -> None:
    api = load()
    pool = CliWorkerPool(
        app_name="relay-probe",
        loader=ApplicationSource(
            module_name="app", path=os.path.realpath(directory / "app.py")
        ).load,
        max_workers=1,
        application=api,
    )
    async with application_lifespan_for(api).lifespan(api.app):
        async with api.live.subscribe(["tables.notes"]) as feed:
            try:
                result = await pool.run(
                    CliRequest(
                        argv=("note", "create", "--text", "cli"),
                        workspace=str(directory),
                        application_context={"headers": {}},
                        environment={},
                        application="ops",
                    )
                )
                assert result["exit_code"] == 0, result
                event = await _next(feed)
            finally:
                await asyncio.to_thread(pool.shutdown)

    assert event.data["operation"] == "insert"
    assert _lines(directory / "hooks") == [f"{os.getpid()} notes"]


async def test_a_pool_write_reaches_the_main_process_once(directory: Path) -> None:
    async with _serve() as (api, client):
        async with api.live.subscribe(["tables.notes"]) as feed:
            created = await client.post("/api/notes", json={"text": "one"})
            event = await _next(feed)
            undone = await client.post("/api/notes", json={"text": "two", "fail": True})

    assert (created.status_code, undone.status_code) == (201, 404)
    assert event.data["operation"] == "insert"
    assert _lines(directory / "hooks") == [f"{os.getpid()} notes"]


async def test_a_pool_publish_reaches_subscribers(directory: Path) -> None:
    async with _serve() as (api, client):
        async with api.live.subscribe(["news"]) as feed:
            await client.post("/api/notes/announce", json={"text": "hello"})
            event = await _next(feed)

    assert dict(event.data) == {"text": "hello"}


async def test_a_job_of_a_pool_starts_without_the_poll_delay(directory: Path) -> None:
    async with _serve() as (_api, client):
        refused = await client.post("/api/notes/unstarted", json={"text": "no"})
        started = await client.post("/api/notes/later", json={"text": "go"})
        deadline = time.monotonic() + 10
        while not _lines(directory / "delivered") and time.monotonic() < deadline:
            await asyncio.sleep(0.02)

    assert started.status_code == 201
    assert _lines(directory / "delivered")[-1].endswith(" go")
    assert _lines(directory / "delivered")[-1].startswith(f"{os.getpid()} ")
    assert refused.status_code == 500  # no autostart="jobs", and nothing has started them


async def test_event_handlers_run_once_where_they_exist(directory: Path) -> None:
    async with _serve() as (api, client):

        def added(payload: str) -> int:
            (directory / "added").write_text(payload)
            return os.getpid()

        quiet = await client.post("/api/notes/emit", json={"name": "nobody"})
        api.events.subscribe("declared", added)
        emitted = (await client.post("/api/notes/emit", json={"name": "declared"})).json()

    assert quiet.json()["results"] == []
    assert emitted["results"] == [emitted["me"], os.getpid()]
    assert emitted["me"] != os.getpid()
    assert _lines(directory / "handled") == [f"{emitted['me']} declared"]
    with closing(sqlite3.connect(directory / "app.db")) as database:
        assert database.execute("SELECT text FROM notes").fetchall() == [("from handler",)]


async def test_a_worker_call_cannot_subscribe(directory: Path) -> None:
    async with _serve() as (_api, client):
        refused = await client.post("/api/notes/watch")

    assert refused.json()["detail"]["code"] == "unavailable_in_worker"


async def test_audit_entries_of_a_worker_live_in_the_main_process(directory: Path) -> None:
    async with _serve() as (api, client):
        api.audit.clear_entries()
        logged = await client.post("/api/notes/audit")
        entries = api.audit.get_entries()

    assert logged.json() == {"seen": ["7"]}
    assert [(entry.table_name, entry.record_id) for entry in entries] == [("notes", 7)]
