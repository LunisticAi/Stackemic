"""End-to-end use of one server process by parallel callers, on every Python build.

Each test starts a real uvicorn process and calls it over HTTP, MCP, WebSockets, and in
process. On a free-threaded build the tests also check that the GIL stays off, that handlers
use more than one core, and that the built wheels install without a compiler. The servers
cover a plain asyncio host, an anyio host, and both HTTP adapters.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import sysconfig
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import websockets
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

pytestmark = pytest.mark.e2e

_WAIT_SECONDS = 60.0

_free_threaded_only = pytest.mark.skipif(
    sysconfig.get_config_var("Py_GIL_DISABLED") != 1,
    reason="needs a free-threaded interpreter",
)

_SERVER = """
import os
import sys

if sys.argv[2] == "asyncio":
    sys.modules["sniffio"] = None  # a host without sniffio

import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextvars import ContextVar
from pathlib import Path

import anyio
import uvicorn
from stackemic import (
    GET,
    POST,
    STREAM,
    BaseModel,
    JobsConfig,
    SchemaManagementConfig,
    Session,
    Stack,
    Stackemic,
    job,
)
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.adapters.starlette import StarletteAdapter
from stackemic.databases import SQLite
from stackemic.schema import Integer, Mapped, String, mapped_column
from stackemic.websocket import WEBSOCKET, WebSocketConnection
from starlette.responses import JSONResponse

HOST_VALUE = ContextVar("host_value", default="unset")
BARRIER = threading.Barrier(8, timeout=20)
CLOSED = threading.Event()
TAIL_CLOSED = threading.Event()


class Load(Stack(BaseModel)):
    __tablename__ = "load"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)

    @POST("meet")
    def meet(self, value: str) -> dict:
        BARRIER.wait()
        return {
            "value": value,
            "host_value": HOST_VALUE.get(),
            "header": self.request.headers.get("x-caller"),
            "session": id(Session.get()),
        }

    @POST("join")
    def join(self, value: int) -> dict:
        BARRIER.wait()
        return {"value": value, "host_value": HOST_VALUE.get(), "session": id(Session.get())}

    @POST("cpu")
    def cpu(self, rounds: int) -> dict:
        return {"total": sum(i * i % 7 for i in range(rounds))}

    @POST("slow")
    def slow(self) -> dict:
        time.sleep(1)
        return {"done": True}

    @GET("state")
    def state(self) -> dict:
        return {
            "gil": getattr(sys, "_is_gil_enabled", lambda: True)(),
            "cpu": time.process_time(),
            "stream_closed": CLOSED.is_set(),
            "titles": [row.title for row in Session.query(Load).all()],
        }

    @POST("add")
    def add(self, title: str) -> dict:
        Session.add(Load(title=title))
        return {"title": title}

    @STREAM
    @GET("count")
    def count(self, items: int) -> Iterator[dict]:
        try:
            for index in range(items):
                yield {"sequence": index}
                time.sleep(0.01)
        finally:
            if items > 1000:
                CLOSED.set()

    @STREAM
    @GET("tail")
    async def tail(self, cleanup: float) -> AsyncIterator[dict]:
        TAIL_CLOSED.clear()
        try:
            yield {"sequence": 0}
            await anyio.sleep(60)
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.sleep(cleanup)
            TAIL_CLOSED.set()

    @POST("enqueue")
    def enqueue(self, key: str) -> dict:
        return {"job": self.jobs.enqueue(Load.process, {"key": key}, idempotency_key=key).id}

    @job
    async def process(self, key: str) -> None:
        async with self.job.finish("succeeded", "terminal:succeeded", {"key": key}):
            Session.add(Load(title=f"job:{key}"))


class Socket(Stack(BaseModel)):
    __tablename__ = "socket"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    @WEBSOCKET("echo")
    async def echo(self, websocket: WebSocketConnection):
        await websocket.accept()
        async for message in websocket.iter_json():
            await websocket.send_json(message)


# The FastAPI adapter has no WebSocket routes.
if sys.argv[3] == "fastapi":
    from stackemic.adapters.fastapi import FastAPIAdapter

    stacks, http = [Load], FastAPIAdapter()
else:
    stacks, http = [Load, Socket], StarletteAdapter()


api = Stackemic(
    "free-threaded-e2e",
    stacks=stacks,
    prefix="/api",
    mode="dev",
    database=SQLite(os.path.abspath("load.db"), journal_mode="wal"),
    schema_management=SchemaManagementConfig(mode="bootstrap"),
    jobs=JobsConfig(),
    adapters=[http, FastMCPAdapter()],
    shutdown_timeout_seconds=1.0,
    policy_defaults={"auth": {"enabled": False, "required": False}},
)
api.fastmcp.server(
    "default",
    endpoints={"Load.meet": {}, "Load.state": {}},
    access="public",
    transports=("streamable-http",),
)


def join_in_process(value: str) -> dict:
    return api.stack(Load).join(value=int(value))


def close_a_stream(cleanup: str) -> dict:
    stream = api.stack(Load).tail(cleanup=float(cleanup))
    first = next(stream)
    stream.close()
    return {"first": first, "closed": TAIL_CLOSED.is_set()}


def close_a_stream_during_shutdown(cleanup: str) -> dict:
    stream = api.stack(Load).tail(cleanup=float(cleanup))
    next(stream)

    def close() -> None:
        try:
            stream.close()
            outcome = "closed" if TAIL_CLOSED.is_set() else "still open"
        except BaseException as exc:
            outcome = repr(exc)
        Path("close-outcome").write_text(outcome, encoding="utf-8")

    threading.Thread(target=close).start()
    return {}


# The synchronous facade of the application, called from threads of the host.
IN_PROCESS = {
    f"/in-process/{call.__name__}": call
    for call in (join_in_process, close_a_stream, close_a_stream_during_shutdown)
}


async def app(scope, receive, send):
    # Each caller has its own value, and a parallel handler must see that one only.
    caller = dict(scope.get("headers", ())).get(b"x-caller", scope.get("query_string", b""))
    HOST_VALUE.set(caller.decode())
    call = IN_PROCESS.get(scope.get("path"))
    if call is None:
        await api.app(scope, receive, send)
        return
    result = await anyio.to_thread.run_sync(call, scope["query_string"].decode())
    await JSONResponse(result)(scope, receive, send)


server = uvicorn.Server(
    uvicorn.Config(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
)
server.run() if sys.argv[2] == "asyncio" else anyio.run(server.serve)
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@dataclass(frozen=True)
class _Server:
    port: int
    process: subprocess.Popen[bytes]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=f"{self.url}/api/load", timeout=_WAIT_SECONDS)

    def mcp(self) -> Client[Any]:
        return Client(StreamableHttpTransport(f"{self.url}/mcp/default"), timeout=_WAIT_SECONDS)


def _wait_until_ready(server: _Server, log: Path) -> None:
    deadline = time.monotonic() + _WAIT_SECONDS
    while time.monotonic() < deadline and server.process.poll() is None:
        try:
            if httpx.get(f"{server.url}/api/load/state", timeout=5).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    raise AssertionError(f"server did not become ready:\n{log.read_text(errors='replace')}")


@contextmanager
def _running_server(
    python: str, tmp_path: Path, *, host: str, adapter: str, env: dict[str, str]
) -> Iterator[_Server]:
    (tmp_path / "server.py").write_text(_SERVER, encoding="utf-8")
    port = _free_port()
    log = tmp_path / "server.log"
    env = {**env, "STACKEMIC_CACHE_DIR": str(tmp_path / "cache")}
    env.pop("STACKEMIC_DEVTOOLS_ORIGIN", None)
    with log.open("wb") as output:
        process = subprocess.Popen(
            [python, "server.py", str(port), host, adapter],
            cwd=tmp_path,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        started = _Server(port, process)
        try:
            _wait_until_ready(started, log)
            yield started
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@pytest.fixture(params=("asyncio-starlette", "anyio-starlette", "anyio-fastapi"))
def server(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[_Server]:
    host, adapter = request.param.split("-")
    with _running_server(
        sys.executable, tmp_path, host=host, adapter=adapter, env=dict(os.environ)
    ) as started:
        yield started


async def _state(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.get("/state")
    assert response.status_code == 200, response.text
    state: dict[str, Any] = response.json()
    return state


async def _post_retrying_busy(
    client: httpx.AsyncClient, path: str, body: dict[str, Any]
) -> httpx.Response:
    # File SQLite has one writer: a parallel write can answer 503 database_busy.
    for _ in range(10):
        response = await client.post(path, json=body)
        if response.status_code != 503:
            break
        await asyncio.sleep(0.1)
    return response


async def _bounded(calls: list[Any], limit: int) -> list[Any]:
    slots = asyncio.Semaphore(limit)

    async def run(call: Any) -> Any:
        async with slots:
            return await call

    return await asyncio.gather(*(run(call) for call in calls))


async def test_parallel_http_calls_are_isolated(server: _Server) -> None:
    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        responses = await asyncio.gather(
            *(
                client.post("/meet", json={"value": f"v{i}"}, headers={"x-caller": f"c{i}"})
                for i in range(8)
            )
        )

    assert [response.status_code for response in responses] == [201] * 8
    bodies = [response.json() for response in responses]
    assert [body["value"] for body in bodies] == [f"v{i}" for i in range(8)]
    assert [body["header"] for body in bodies] == [f"c{i}" for i in range(8)]
    assert [body["host_value"] for body in bodies] == [f"c{i}" for i in range(8)]
    assert len({body["session"] for body in bodies}) == 8


async def _meet_over_mcp(server: _Server) -> list[str]:
    async with server.mcp() as client:
        results = await asyncio.gather(
            *(client.call_tool("load_meet", {"value": f"v{i}"}) for i in range(8))
        )
    return [result.structured_content["value"] for result in results]


async def test_parallel_mcp_calls(server: _Server) -> None:
    async with asyncio.timeout(_WAIT_SECONDS):
        assert await _meet_over_mcp(server) == [f"v{i}" for i in range(8)]


@_free_threaded_only
async def test_gil_stays_off(server: _Server) -> None:
    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        await _state(client)
        async with server.mcp() as mcp:
            await mcp.call_tool("load_state", {})
        assert (await _state(client))["gil"] is False


@_free_threaded_only
async def test_cpu_work_uses_more_than_one_core(server: _Server) -> None:
    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        before = (await _state(client))["cpu"]
        started = time.monotonic()
        responses = await _bounded(
            [client.post("/cpu", json={"rounds": 2_000_000}) for _ in range(32)], 8
        )
        elapsed = time.monotonic() - started
        used = (await _state(client))["cpu"] - before

    assert [response.status_code for response in responses] == [201] * 32
    assert used / elapsed > 1.5


async def test_parallel_writes(server: _Server) -> None:
    titles = [f"t{i}" for i in range(40)]
    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        responses = await _bounded(
            [_post_retrying_busy(client, "/add", {"title": title}) for title in titles], 4
        )
        stored = (await _state(client))["titles"]

    assert [response.status_code for response in responses] == [201] * 40
    assert sorted(stored) == sorted(titles)


def _sequence(line: str) -> int | None:
    data = line.removeprefix("data:").strip()
    if not data.startswith("{"):
        return None
    return json.loads(data).get("sequence")


async def test_parallel_streams(server: _Server) -> None:
    async def read(client: httpx.AsyncClient) -> list[int]:
        async with client.stream("GET", "/count", params={"items": 20}) as response:
            assert response.status_code == 200
            found = [_sequence(line) async for line in response.aiter_lines()]
        return [value for value in found if value is not None]

    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        streams = await asyncio.gather(*(read(client) for _ in range(8)))
        assert streams == [list(range(20))] * 8

        async with client.stream("GET", "/count", params={"items": 100_000}) as response:
            async for line in response.aiter_lines():
                if _sequence(line) is not None:
                    break
        while not (await _state(client))["stream_closed"]:
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("server", ("asyncio-starlette", "anyio-starlette"), indirect=True)
async def test_websockets_during_sync_load(server: _Server) -> None:
    url = f"ws://127.0.0.1:{server.port}/api/socket/echo"

    async def echo(socket_id: int) -> list[Any]:
        async with websockets.connect(url) as connection:
            received = []
            for index in range(20):
                await connection.send(json.dumps([socket_id, index]))
                received.append(json.loads(await connection.recv()))
            return received

    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        load = [client.post("/cpu", json={"rounds": 500_000}) for _ in range(8)]
        echoes, responses = await asyncio.gather(
            asyncio.gather(*(echo(i) for i in range(8))), asyncio.gather(*load)
        )

    assert echoes == [[[i, index] for index in range(20)] for i in range(8)]
    assert [response.status_code for response in responses] == [201] * 8


async def test_jobs_run_once(server: _Server) -> None:
    keys = [f"k{i}" for i in range(20)]
    expected = sorted(f"job:{key}" for key in keys)
    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        responses = await _bounded(
            [_post_retrying_busy(client, "/enqueue", {"key": key}) for key in keys], 4
        )
        assert [response.status_code for response in responses] == [201] * 20
        while len(stored := (await _state(client))["titles"]) < len(keys):
            await asyncio.sleep(0.1)

    assert sorted(stored) == expected


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGTERM delivery")
async def test_shutdown_during_a_request(server: _Server) -> None:
    async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
        call = asyncio.create_task(client.post("/slow", json={}))
        await asyncio.sleep(0.3)
        server.process.send_signal(signal.SIGTERM)
        response = await call

    assert response.status_code == 201
    assert server.process.wait(timeout=15) in (0, -signal.SIGTERM)


async def test_parallel_in_process_calls(server: _Server) -> None:
    async with asyncio.timeout(_WAIT_SECONDS), httpx.AsyncClient(timeout=_WAIT_SECONDS) as client:
        responses = await asyncio.gather(
            *(client.get(f"{server.url}/in-process/join_in_process?{i}") for i in range(8))
        )

    assert [response.status_code for response in responses] == [200] * 8
    bodies = [response.json() for response in responses]
    assert [body["value"] for body in bodies] == list(range(8))
    assert [body["host_value"] for body in bodies] == [str(i) for i in range(8)]
    assert len({body["session"] for body in bodies}) == 8


async def test_in_process_stream_close_waits_for_the_handler(server: _Server) -> None:
    async with asyncio.timeout(_WAIT_SECONDS), httpx.AsyncClient(timeout=_WAIT_SECONDS) as client:
        response = await client.get(f"{server.url}/in-process/close_a_stream?0.3")

    assert response.json() == {"first": {"sequence": 0}, "closed": True}


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no SIGTERM delivery")
async def test_shutdown_while_an_in_process_stream_closes(server: _Server, tmp_path: Path) -> None:
    # The handler cleans up for longer than the drain time, so the shutdown cancels the portal.
    async with asyncio.timeout(_WAIT_SECONDS), httpx.AsyncClient(timeout=_WAIT_SECONDS) as client:
        await client.get(f"{server.url}/in-process/close_a_stream_during_shutdown?4")
    server.process.send_signal(signal.SIGTERM)

    assert server.process.wait(timeout=30) in (0, -signal.SIGTERM)
    assert (tmp_path / "close-outcome").read_text(encoding="utf-8") == "closed"


# The packages that the installation guide lists as supported, and the relay of FastMCP.
_PACKAGES = (
    "packages/stackemic",
    "packages/adapters/starlette",
    "packages/adapters/fastapi",
    "packages/adapters/cli",
    "packages/adapters/fastmcp",
    "packages/adapters/fastmcp/relay",
    "packages/plugins/auth",
    "packages/plugins/caching",
    "packages/plugins/idempotency",
)


def _uv(*arguments: str, cwd: Path) -> None:
    done = subprocess.run(["uv", *arguments], cwd=cwd, capture_output=True, text=True, timeout=600)
    assert done.returncode == 0, f"uv {' '.join(arguments)}\n{done.stdout}\n{done.stderr}"


@_free_threaded_only
async def test_wheels_install_without_a_compiler_and_serve(tmp_path: Path) -> None:
    repository = Path(__file__).resolve().parents[4]
    wheels = tmp_path / "wheels"
    for package in _PACKAGES:
        _uv(
            "build", "--wheel", "--python", sys.executable, "--out-dir", str(wheels), package,
            cwd=repository,
        )  # fmt: skip
    environment = tmp_path / "environment"
    _uv("venv", "--python", sys.executable, str(environment), cwd=tmp_path)
    python = str(environment / "bin" / "python")
    _uv(
        "pip", "install", "--python", python, "--only-binary", ":all:",
        *(str(wheel) for wheel in sorted(wheels.glob("*.whl"))), "uvicorn", "websockets",
        cwd=tmp_path,
    )  # fmt: skip

    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    with _running_server(python, tmp_path, host="anyio", adapter="starlette", env=env) as server:
        async with asyncio.timeout(_WAIT_SECONDS), server.client() as client:
            assert await _meet_over_mcp(server) == [f"v{i}" for i in range(8)]
            assert (await _state(client))["gil"] is False
