"""End-to-end use of a server with worker pools: parallel callers, lost processes, shutdown.

Each test starts a real uvicorn process with one pool of four workers. After each test no
process stays, the database is intact, and no credential of a caller is in the output.
"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import psutil
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals"),
]

_WAIT_SECONDS = 60.0
_CREDENTIAL = "e2e-worker-credential-7f3a"
_HEADERS = {"authorization": f"Bearer {_CREDENTIAL}"}

_APP = """
import os
import time
from collections.abc import Iterator
from pathlib import Path

from stackemic import GET, POST, STREAM, BaseModel, Session, Stack, Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column

HERE = Path(__file__).parent


def wait_for(ready) -> None:
    deadline = time.monotonic() + 30
    while not ready():
        if time.monotonic() > deadline:
            raise TimeoutError
        time.sleep(0.01)


class Load(Stack(BaseModel)):
    __tablename__ = "load"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)

    @POST("meet")
    def meet(self, value: str, others: int) -> dict:
        # The call ends only when all the callers are inside their handler.
        (HERE / f"met-{value}").touch()
        wait_for(lambda: len(list(HERE.glob("met-*"))) >= others)
        return {"value": value, "pid": os.getpid()}

    @POST("add")
    def add(self, title: str) -> dict:
        Session.add(Load(title=title))
        return {"pid": os.getpid()}

    @POST("hold")
    def hold(self, title: str) -> dict:
        Session.add(Load(title=title))
        Session.flush()
        (HERE / "holding").write_text(str(os.getpid()))
        wait_for(lambda: False)
        return {}

    @POST("fail")
    def fail(self) -> dict:
        raise RuntimeError("the handler failed")

    @STREAM
    @GET("ticks")
    def ticks(self) -> Iterator[dict]:
        while True:
            yield {"pid": os.getpid()}
            time.sleep(0.01)

    @GET("pools")
    def pools(self) -> dict:
        return api.workers.snapshot()

    @GET("titles")
    def titles(self) -> dict:
        return {"pid": os.getpid(), "titles": [row.title for row in Session.query(Load).all()]}


api = Stackemic(
    "worker-pools-e2e",
    stacks=[Load],
    prefix="/api",
    mode="dev",
    database=SQLite(str(HERE / "load.db")),
    schema_management={"mode": "bootstrap"},
    adapters=[StarletteAdapter(), FastMCPAdapter()],
    shutdown_timeout_seconds=1.0,
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
api.fastmcp.server(
    "default", endpoints=["Load.meet"], access="public", transports=("streamable-http",)
)
app = api.app
"""

_WORKERS = """
from app import api

api.workers.pool(
    "load",
    endpoints=["Load.meet", "Load.add", "Load.hold", "Load.fail", "Load.ticks"],
    processes=4,
)
"""


class _Server:
    def __init__(self, directory: Path) -> None:
        (directory / "app.py").write_text(_APP, encoding="utf-8")
        (directory / "workers.py").write_text(_WORKERS, encoding="utf-8")
        self.directory = directory
        self.log = directory / "server.log"
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.port = int(listener.getsockname()[1])
        with self.log.open("wb") as output:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app:app", "--port", str(self.port)]
                + ["--timeout-graceful-shutdown", "1"],
                cwd=directory,
                env={**os.environ, "STACKEMIC_CACHE_DIR": str(directory / "cache")},
                stdout=output,
                stderr=subprocess.STDOUT,
            )
        self.children: set[psutil.Process] = set()

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{self.port}/api/load",
            timeout=_WAIT_SECONDS,
            headers=_HEADERS,
        )

    def mcp(self) -> Client[Any]:
        url = f"http://127.0.0.1:{self.port}/mcp/default"
        return Client(StreamableHttpTransport(url, headers=_HEADERS), timeout=_WAIT_SECONDS)

    def wait_until_ready(self) -> None:
        deadline = time.monotonic() + _WAIT_SECONDS
        while True:
            assert self.process.poll() is None and time.monotonic() < deadline, self.output()
            try:
                if httpx.get(f"http://127.0.0.1:{self.port}/api/load/titles").is_success:
                    break
            except httpx.TransportError:
                time.sleep(0.05)
        self.note_children()

    def note_children(self) -> None:
        self.children.update(psutil.Process(self.process.pid).children(recursive=True))

    def output(self) -> str:
        return self.log.read_text(encoding="utf-8", errors="replace")

    async def holding(self) -> int:
        """Return the PID of the worker that is inside ``hold``."""

        path = self.directory / "holding"
        async with asyncio.timeout(_WAIT_SECONDS):
            while not path.exists() or not path.read_text():
                await asyncio.sleep(0.02)
        return int(path.read_text())

    def titles(self) -> list[str]:
        with closing(sqlite3.connect(self.directory / "load.db")) as connection, connection:
            return [row[0] for row in connection.execute("SELECT title FROM load ORDER BY id")]

    def assert_clean(self) -> None:
        self.process.wait(timeout=30)
        _, alive = psutil.wait_procs(self.children, timeout=30)
        assert not alive, self.output()
        with closing(sqlite3.connect(self.directory / "load.db")) as connection, connection:
            assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert _CREDENTIAL not in self.output()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[_Server]:
    started = _Server(tmp_path)
    try:
        started.wait_until_ready()
        yield started
        if started.process.poll() is None:
            started.note_children()
            started.process.terminate()
        started.assert_clean()
    finally:
        if started.process.poll() is None:
            started.process.kill()
            started.process.wait()
        for child in started.children:
            if child.is_running():
                child.kill()


async def test_http_and_mcp_callers_use_every_worker(server: _Server) -> None:
    async def over_mcp(value: str) -> Any:
        async with server.mcp() as mcp:
            result = await mcp.call_tool("load_meet", {"value": value, "others": 4})
        return result.structured_content

    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:

        async def over_http(value: str) -> Any:
            response = await client.post("/meet", json={"value": value, "others": 4})
            assert response.status_code == 201, response.text
            return response.json()

        answers = await asyncio.gather(over_http("a"), over_http("b"), over_mcp("c"), over_mcp("d"))
        own = (await client.get("/titles")).json()["pid"]

    assert [answer["value"] for answer in answers] == ["a", "b", "c", "d"]
    pids = {answer["pid"] for answer in answers}
    assert len(pids) == 4
    assert own == server.process.pid
    assert pids <= {child.pid for child in server.children}


async def test_a_killed_worker_loses_only_its_call(server: _Server) -> None:
    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        assert (await client.post("/add", json={"title": "before"})).status_code == 201
        call = asyncio.create_task(client.post("/hold", json={"title": "lost"}))
        killed = await server.holding()
        os.kill(killed, signal.SIGKILL)
        lost = await call
        failed = await client.post("/fail")
        after = await client.post("/add", json={"title": "after"})
        # A new process takes the place of the killed one.
        while True:
            server.note_children()
            running = [child for child in server.children if child.is_running()]
            if len([child for child in running if child.pid != killed]) >= 5:
                break
            await asyncio.sleep(0.1)

    assert (lost.status_code, lost.json()["detail"]["code"]) == (503, "worker_crashed")
    assert failed.status_code == 500
    assert after.status_code == 201
    assert server.titles() == ["before", "after"]


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGKILL])
async def test_the_server_stops_during_a_call(server: _Server, stop: signal.Signals) -> None:
    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        assert (await client.post("/add", json={"title": "before"})).status_code == 201
        call = asyncio.create_task(client.post("/hold", json={"title": "lost"}))
        await server.holding()
        server.process.send_signal(stop)
        await asyncio.gather(call, return_exceptions=True)

    await asyncio.to_thread(server.assert_clean)
    assert server.titles() == ["before"]


@pytest.mark.parametrize("stop", [signal.SIGTERM, signal.SIGKILL])
async def test_the_server_stops_during_a_stream(server: _Server, stop: signal.Signals) -> None:
    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        received = 0
        try:
            async with client.stream("GET", "/ticks") as response:
                assert response.status_code == 200
                async for line in response.aiter_lines():
                    received += line.startswith("data:")
                    if received == 3:
                        server.process.send_signal(stop)
        except httpx.TransportError:
            pass

    assert received >= 3
    await asyncio.to_thread(server.assert_clean)


async def test_a_forced_stop_ends_the_calls_that_wait(server: _Server) -> None:
    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        calls = [
            asyncio.create_task(client.post("/hold", json={"title": f"lost {number}"}))
            for number in range(4)
        ]
        while (await client.get("/pools")).json()["load"]["running"] < 4:
            await asyncio.sleep(0.02)
        calls.append(asyncio.create_task(client.post("/add", json={"title": "waiting"})))
        while (await client.get("/pools")).json()["load"]["queued"] < 1:
            await asyncio.sleep(0.02)
        server.process.send_signal(signal.SIGTERM)
        endings = await asyncio.gather(*calls, return_exceptions=True)

    await asyncio.to_thread(server.assert_clean)
    for ending in endings:
        assert isinstance(ending, httpx.TransportError) or ending.status_code >= 500, ending
    assert server.titles() == []
