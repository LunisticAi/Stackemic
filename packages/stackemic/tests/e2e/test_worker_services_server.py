"""End-to-end use of the services of an endpoint that runs in a worker process.

Each test starts the real server with ``stackemic run`` and talks to it over HTTP and WebSocket.
The journeys run twice, without a pool and with a pool of two workers, and expect the same answers.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psutil
import pytest
from websockets.asyncio.client import connect

from ._worker_server import WAIT_SECONDS, WorkerServer, served

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals"),
]

_TOKEN = "e2e-services-token-51c2"

_APP = """
import os
import time
from collections.abc import Iterator
from pathlib import Path

from sqlalchemy import update

from stackemic import (
    GET,
    POST,
    STREAM,
    BaseModel,
    DownloadFile,
    JobsConfig,
    Session,
    Stack,
    Stackemic,
    UploadFile,
    job,
)
from stackemic.adapters.lancedb import LanceDB
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.core.errors import NotFoundError, PermissionDeniedError
from stackemic.databases import SQLite
from stackemic.embeddings import DeterministicEmbedder
from stackemic.live import LiveMessage
from stackemic.plugins.caching import Cache, CacheEntry, InMemoryCache
from stackemic.plugins.idempotency import Idempotency
from stackemic.schema import Integer, Mapped, String, Text, mapped_column
from stackemic.vectors import Embedded, Vectors
from stackemic.websocket import WEBSOCKET, WebSocketConnection

HERE = Path(__file__).parent
cache = Cache(backend=InMemoryCache())


def record(name: str, value: object) -> None:
    with (HERE / name).open("a") as log:
        log.write(f"{os.getpid()} {value}\\n")


class Recording(DeterministicEmbedder):
    def embed(self, texts):
        record("embedded", len(texts))
        return super().embed(texts)


class Counter(Stack(BaseModel)):
    __tablename__ = "counters"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    value: Mapped[int] = mapped_column(Integer, nullable=False)

    @POST("reset")
    def reset(self) -> dict:
        Session.add(Counter(id=1, value=0))
        return {}

    @POST("bump")
    def bump(self) -> dict:
        Session.execute(
            update(Counter).where(Counter.id == 1).values(value=Counter.value + 1)
        )
        return {"pid": os.getpid()}

    @GET("value")
    def current(self) -> dict:
        return {"value": Session.query(Counter.value).scalar(), "pid": os.getpid()}


class Memo(Stack(BaseModel)):
    __tablename__ = "memos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    body: Mapped[str] = Embedded(mapped_column(Text), "semantic")

    @POST("", autostart="jobs")
    def create(self, body: str) -> dict:
        Session.add(Memo(body=body))
        return {"pid": os.getpid()}

    @GET("search")
    async def search(self, q: str) -> dict:
        found = await Vectors.resource(Memo).query(query=q).limit(1).records()
        return {"found": [match.record.body for match in found], "pid": os.getpid()}


class Note(Stack(BaseModel)):
    __tablename__ = "notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(String)

    @WEBSOCKET("feed", auth=False, message_type=LiveMessage)
    async def feed(self, websocket: WebSocketConnection, topics: list[str]):
        await self.live.stream(websocket, topics)

    @GET("ready", auth=False)
    def ready(self) -> dict:
        return {}

    @POST("")
    def create(self, text: str, fail: bool = False) -> dict:
        record("ran", text)
        Session.add(Note(text=text))
        Session.flush()
        if fail:
            raise NotFoundError("Undone.")
        return {"text": text, "pid": os.getpid()}

    @GET("texts")
    def texts(self) -> dict:
        return {"texts": [note.text for note in Session.query(Note).order_by(Note.id)]}

    @POST("announce")
    def announce(self, text: str) -> dict:
        self.live.publish("news", data={"text": text})
        return {}

    @POST("later", autostart="jobs")
    def later(self, text: str, fail: bool = False) -> dict:
        self.jobs.enqueue(Note.deliver, {"text": text}, idempotency_key=text)
        if fail:
            raise NotFoundError("Undone.")
        return {}

    @job
    async def deliver(self, text) -> None:
        record("delivered", text)

    @POST("emit")
    async def emit(self, text: str) -> dict:
        await self.events.emit("noted", text)
        return {}

    @POST("pair", autostart="jobs")
    async def pair(self, text: str, fail: bool = False) -> dict:
        # An endpoint of another class, in the same transaction.
        await api.astack(Memo).create(body=f"{text} memo")
        Session.add(Note(text=f"{text} note"))
        if fail:
            raise NotFoundError("Undo both.")
        return {}

    @POST("once", idempotency={"scope": "application"})
    def once(self, text: str, crash: bool = False) -> dict:
        Session.add(Note(text=text))
        Session.flush()
        if crash and not (HERE / "crashed").exists():
            (HERE / "crashed").touch()
            os._exit(3)
        return {"text": text}

    @POST("slow", resilience={"timeout_seconds": 0.5})
    def slow(self, text: str) -> dict:
        Session.add(Note(text=text))
        Session.flush()
        time.sleep(1.5)
        return {}

    @POST("upload")
    async def upload(self, file: UploadFile) -> dict:
        body = await file.read()
        return {"name": file.filename, "size": len(body)}

    @GET("download")
    def download(self) -> DownloadFile:
        return DownloadFile.from_bytes(bytes(range(256)) * 1024, filename="data.bin")

    @STREAM
    @GET("count")
    def count(self, to: int) -> Iterator[dict]:
        for number in range(to):
            yield {"n": number}

    @GET("cached")
    def cached(self) -> dict:
        entry = cache.backend.get("shared")
        if entry is None:
            entry = CacheEntry({"filled_by": os.getpid()}, time.time())
            cache.backend.set("shared", entry)
        return {**entry.value, "pid": os.getpid()}


class Solo(Stack(BaseModel)):
    __tablename__ = "solos"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    @GET("hold")
    def hold(self) -> dict:
        record("holding", "started")
        while not (HERE / "release").exists():
            time.sleep(0.02)
        record("holding", "ended")
        return {}

    @STREAM
    @GET("ticks")
    def ticks(self) -> Iterator[dict]:
        try:
            while True:
                yield {"pid": os.getpid()}
                time.sleep(0.01)
        finally:
            record("ticking", "closed")

    @POST("stuck", resilience={"timeout_seconds": 0.5})
    def stuck(self) -> dict:
        while True:
            time.sleep(0.02)

    @GET("quick")
    def quick(self) -> dict:
        return {"pid": os.getpid()}


def authorize(route_spec, request, config) -> None:
    # A call between endpoints has no transport request, so it carries no header.
    if getattr(request, "headers", {}).get("authorization") not in {None, "Bearer __TOKEN__"}:
        raise PermissionDeniedError("denied")


api = Stackemic(
    "worker-services-e2e",
    stacks=[Counter, Memo, Note, Solo],
    prefix="/api",
    mode="dev",
    project_root=HERE,
    database=SQLite(str(HERE / "app.db"), journal_mode="wal"),
    schema_management={"mode": "bootstrap"},
    adapters=[StarletteAdapter()],
    plugins=[Idempotency(), cache],
    # With pools, a job that runs soon was announced by its worker, not found by a poll.
    jobs=JobsConfig(poll_interval_seconds=30 if (HERE / "workers.py").exists() else 0.1),
    vectors=LanceDB(uri=str(HERE / "lancedb")),
    embeddings={"semantic": Recording(8)},
    shutdown_timeout_seconds=1.0,
    auth_policy=authorize,
    policy_defaults={"auth": {"enabled": True}},
)


@api.events.on("noted")
def noted(text) -> None:
    Session.add(Note(text=f"{text} handled"))


app = api.app
""".replace("__TOKEN__", _TOKEN)

_WORKERS = """
from app import api

api.workers.pool("work", endpoints=["Note.*", "Memo.*", "Counter.*"], processes=2)
api.workers.pool("solo", endpoints=["Solo.*"], processes=1, queue_limit=0)
"""


class _Server(WorkerServer):
    ready_path = "/api/notes/ready"
    headers = {"authorization": f"Bearer {_TOKEN}"}
    secrets = (_TOKEN,)

    def __init__(self, directory: Path, *options: str, workers: str | None = _WORKERS) -> None:
        super().__init__(directory, _APP, workers, *options)

    def notes(self, prefix: str) -> list[str]:
        """Return the stored notes of one journey."""

        return self.rows("SELECT text FROM notes WHERE text LIKE ? ORDER BY id", f"{prefix}%")

    @asynccontextmanager
    async def feed(self, *topics: str) -> AsyncIterator[Any]:
        """Subscribe as a live page does, and yield a function that returns the next event."""

        url = f"ws://127.0.0.1:{self.port}/api/notes/feed?topics={quote(json.dumps(topics))}"
        async with connect(url) as page:
            for _ in topics:
                assert json.loads(await page.recv())["kind"] == "reset"

            async def next_event() -> Any:
                async with asyncio.timeout(WAIT_SECONDS):
                    return json.loads(await page.recv())

            yield next_event


@pytest.fixture(scope="module", params=[None, _WORKERS], ids=["main", "pool"])
def server(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[_Server]:
    """One server for all the journeys of a mode, so each journey uses its own texts."""

    yield from served(_Server(tmp_path_factory.mktemp("services"), workers=request.param))


@pytest.fixture
def pooled(tmp_path: Path) -> Iterator[_Server]:
    yield from served(_Server(tmp_path, workers=_WORKERS))


async def test_a_live_page_sees_committed_writes_and_messages(server: _Server) -> None:
    async with server.client() as client, server.feed("tables.notes") as change:
        undone = await client.post("/notes", json={"text": "live undone", "fail": True})
        created = await client.post("/notes", json={"text": "live kept"})
        event = await change()
        async with server.feed("news") as news:
            await client.post("/notes/announce", json={"text": "hello"})
            message = await news()

    assert (undone.status_code, undone.json()["detail"]["message"]) == (404, "Undone.")
    assert created.status_code == 201
    server.is_worker(created.json()["pid"])
    # The undone write gave no event, so the first event is the one of the second write.
    assert (event["kind"], event["data"]["operation"]) == ("event", "insert")
    assert [int(event["key"])] == server.rows("SELECT id FROM notes WHERE text = ?", "live kept")
    assert message["data"] == {"text": "hello"}
    assert server.notes("live") == ["live kept"]


async def test_jobs_events_and_nested_calls_follow_the_transaction(server: _Server) -> None:
    async with server.client() as client:
        undone = await client.post("/notes/later", json={"text": "undone job", "fail": True})
        started = time.monotonic()
        queued = await client.post("/notes/later", json={"text": "job"})
        delivered = await server.until("delivered", " job")
        waited = time.monotonic() - started
        emitted = await client.post("/notes/emit", json={"text": "flow event"})
        paired = await client.post("/notes/pair", json={"text": "flow both"})
        undone_pair = await client.post("/notes/pair", json={"text": "flow none", "fail": True})

    assert [undone.status_code, undone_pair.status_code] == [404, 404]
    assert [queued.status_code, emitted.status_code, paired.status_code] == [201, 201, 201]
    assert delivered == f"{server.process.pid} job"
    assert server.lines("delivered") == [delivered]
    assert waited < 15
    assert server.notes("flow") == ["flow event handled", "flow both note"]
    assert server.rows("SELECT body FROM memos WHERE body LIKE 'flow%'") == ["flow both memo"]


async def test_vector_search_uses_one_model_for_all_processes(server: _Server) -> None:
    async with asyncio.timeout(WAIT_SECONDS), server.client() as client:
        for body in ("red apple", "blue whale", "green tree"):
            created = await client.post("/memos", json={"body": body})
            assert created.status_code == 201, created.text + server.output()[-4000:]

        async def find(q: str) -> Any:
            while True:
                response = await client.get("/memos/search", params={"q": q})
                # A job creates the index and the vectors after the commit.
                creating = "was not found" in response.text and response.status_code == 500
                if response.status_code != 404 and not creating:
                    assert response.status_code == 200, response.text
                    if response.json()["found"]:
                        return response.json()
                await asyncio.sleep(0.1)

        while (await find("green tree"))["found"] != ["green tree"]:
            await asyncio.sleep(0.1)
        answers = await asyncio.gather(*(find("blue whale") for _ in range(16)))

    assert [answer["found"] for answer in answers] == [["blue whale"]] * 16
    pids = {answer["pid"] for answer in answers}
    assert all(server.is_worker(pid) is server.pooled for pid in pids)
    assert len(pids) == (2 if server.pooled else 1)
    assert {line.split()[0] for line in server.lines("embedded")} == {str(server.process.pid)}


async def test_files_streams_and_the_cache(server: _Server) -> None:
    content = os.urandom(300_000)
    async with server.client() as client:
        uploaded = await client.post("/notes/upload", files={"file": ("a.bin", content)})
        downloaded = await client.get("/notes/download")
        async with client.stream("GET", "/notes/count", params={"to": 50}) as stream:
            lines = [line async for line in stream.aiter_lines() if line.startswith("data:")]
        cached = [
            response.json()
            for response in await asyncio.gather(*(client.get("/notes/cached") for _ in range(12)))
        ]
        cached.append((await client.get("/notes/cached")).json())

    assert uploaded.json() == {"name": "a.bin", "size": 300_000}
    assert downloaded.content == bytes(range(256)) * 1024
    assert "data.bin" in downloaded.headers["content-disposition"]
    numbers = [json.loads(line[5:]) for line in lines]
    assert [item["n"] for item in numbers if "n" in item] == list(range(50))
    # The last read comes after every fill: its value is the shared one of the main process.
    assert cached[-1]["filled_by"] in {answer["pid"] for answer in cached}


async def test_simultaneous_updates_of_a_shared_row_lose_nothing(server: _Server) -> None:
    async with server.client() as client:
        assert (await client.post("/counters/reset")).status_code == 201
        bumps = await asyncio.gather(*(client.post("/counters/bump") for _ in range(60)))
        values = await asyncio.gather(*(client.get("/counters/value") for _ in range(8)))

    assert {response.status_code for response in bumps} == {201}
    assert len({response.json()["pid"] for response in bumps}) == (2 if server.pooled else 1)
    assert {response.json()["value"] for response in values} == {60}


async def test_a_refused_caller_never_runs_the_endpoint(server: _Server) -> None:
    async with server.client(authorization="Bearer wrong") as stranger:
        refused = await stranger.post("/notes", json={"text": "stranger"})
        invalid = await stranger.post("/notes", json={"wrong": 1})
    async with server.client() as client:
        unreadable = await client.post("/notes", json={"wrong": 1})

    assert (refused.status_code, invalid.status_code) == (403, 403)
    assert unreadable.status_code == 422
    assert not [line for line in server.lines("ran") if line.endswith("stranger")]
    assert server.notes("stranger") == []


async def test_a_timeout_writes_nothing(server: _Server) -> None:
    # The two processes watch the same deadline, and either one can see it first.
    rounds = 6
    async with server.client() as client:
        for number in range(rounds):
            slow = await client.post("/notes/slow", json={"text": "timeout late"})
            after = await client.post("/notes", json={"text": f"timeout after {number}"})
            assert (slow.status_code, slow.json()["detail"]["code"]) == (503, "request_timeout")
            assert after.status_code == 201, after.text
            assert after.json()["text"] == f"timeout after {number}"
        await asyncio.sleep(1.5)

    assert server.notes("timeout") == [f"timeout after {number}" for number in range(rounds)]


async def test_a_repeated_request_replays_its_answer(server: _Server) -> None:
    async with server.client(**{"idempotency-key": "first"}) as client:
        first = await client.post("/notes/once", json={"text": "once"})
        again = await client.post("/notes/once", json={"text": "once"})

    assert (first.status_code, again.status_code) == (201, 201)
    assert first.json() == again.json() == {"text": "once"}
    assert again.headers["idempotency-replayed"] == "true"
    assert server.notes("once") == ["once"]


async def test_a_retry_after_a_crash_writes_one_row(pooled: _Server) -> None:
    async with pooled.client(**{"idempotency-key": "crash"}) as client:
        lost = await client.post("/notes/once", json={"text": "once", "crash": True})
        retried = await client.post("/notes/once", json={"text": "once", "crash": True})

    assert (lost.status_code, lost.json()["detail"]["code"]) == (503, "worker_crashed")
    assert (retried.status_code, retried.json()) == (201, {"text": "once"})
    assert pooled.notes("once") == ["once"]


async def test_a_reader_that_leaves_ends_its_stream(server: _Server) -> None:
    async with asyncio.timeout(WAIT_SECONDS), server.client() as client:
        received: list[str] = []
        async with client.stream("GET", "/solos/ticks") as stream:
            async for line in stream.aiter_lines():
                if line.startswith("data:"):
                    received.append(line)
                if len(received) == 3:
                    break
        closed = await server.until("ticking", "closed")
        while (free := await client.get("/solos/quick")).status_code == 503:
            await asyncio.sleep(0.05)

    # The process that ran the stream is free for the next call.
    assert free.json()["pid"] == int(closed.split()[0])
    server.is_worker(free.json()["pid"])


async def test_a_full_pool_refuses_until_its_call_ends(pooled: _Server) -> None:
    async with asyncio.timeout(WAIT_SECONDS), pooled.client() as client:
        worker = (await client.get("/solos/quick")).json()["pid"]
        async with pooled.client() as leaving:
            held = asyncio.create_task(leaving.get("/solos/hold"))
            await pooled.until("holding", "started")
            busy = await client.get("/solos/quick")
            other = await client.get("/notes/texts")  # the other pool still answers
            held.cancel()
            await asyncio.gather(held, return_exceptions=True)
        # An HTTP caller that leaves does not stop its call, as without a pool.
        abandoned = await client.get("/solos/quick")
        (pooled.directory / "release").touch()
        await pooled.until("holding", "ended")
        while (free := await client.get("/solos/quick")).status_code == 503:
            await asyncio.sleep(0.05)

    for refused in (busy, abandoned):
        assert (refused.status_code, refused.json()["detail"]["code"]) == (503, "worker_pool_busy")
    assert other.status_code == 200
    assert (free.status_code, free.json()["pid"]) == (200, worker)


async def test_a_call_that_ignores_its_deadline_loses_its_worker(pooled: _Server) -> None:
    async with asyncio.timeout(WAIT_SECONDS), pooled.client() as client:
        worker = (await client.get("/solos/quick")).json()["pid"]
        stuck = await client.post("/solos/stuck")
        while (free := await client.get("/solos/quick")).status_code == 503:
            await asyncio.sleep(0.05)
        pooled.note_children()

    assert (stuck.status_code, stuck.json()["detail"]["code"]) == (503, "request_timeout")
    assert free.status_code == 200
    assert free.json()["pid"] != worker
    assert not psutil.pid_exists(worker)


async def test_two_server_processes_have_their_own_pools(tmp_path: Path) -> None:
    server = _Server(tmp_path, "--processes", "2")
    try:
        server.wait_until_ready()

        async def bump() -> int:
            async with server.client() as client:  # a new connection can reach either server
                response = await client.post("/counters/bump")
            assert response.status_code == 201, response.text
            return int(response.json()["pid"])

        async with server.client() as client:
            assert (await client.post("/counters/reset")).status_code == 201
        pids: set[int] = set()
        calls = 0
        async with asyncio.timeout(WAIT_SECONDS):
            while len(pids) < 4:
                pids.update(await asyncio.gather(*(bump() for _ in range(16))))
                calls += 16
        server.note_children()
    finally:
        server.stop()

    # Two servers with two workers each. No update is lost between the four processes.
    assert pids <= {child.pid for child in server.children}
    assert server.rows("SELECT value FROM counters") == [calls]


def test_a_wrong_selector_stops_the_server(tmp_path: Path) -> None:
    server = _Server(tmp_path, workers=_WORKERS.replace("Solo.*", "Solo.absent"))
    try:
        assert server.process.wait(timeout=WAIT_SECONDS) != 0
    finally:
        server.stop()

    assert "Solo.absent" in server.output()
    assert not (tmp_path / "app.db").exists()
