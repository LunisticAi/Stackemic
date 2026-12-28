"""Throughput, latency, start time and memory of worker pools on a real server."""

from __future__ import annotations

import asyncio
import socket
import statistics
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import httpx
import psutil
import pytest

pytestmark = pytest.mark.benchmark

_CALLERS = 16
_SECONDS = 10.0
_WARMUP_SECONDS = 2.0
_START_TIMEOUT_SECONDS = 120.0

_APP = textwrap.dedent(
    """
    import time
    from pathlib import Path

    from stackemic import GET, BaseModel, Stack, Stackemic
    from stackemic.adapters.starlette import StarletteAdapter
    from stackemic.databases import SQLite
    from stackemic.schema import Integer, Mapped, mapped_column


    class Task(Stack(BaseModel)):
        __tablename__ = "tasks"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)

        @GET("work", auth=False)
        def work(self) -> dict:
            total = 0
            # CPU time of this thread: waiting for the GIL does not count as work.
            end = time.thread_time() + 0.030
            while time.thread_time() < end:
                total += sum(range(200))
            return {"total": total}

        @GET("body", auth=False)
        def body(self) -> dict:
            return {"rows": [{"id": index, "text": "x" * 180} for index in range(1000)]}


    api = Stackemic(
        "pool-benchmark",
        stacks=[Task],
        adapters=[StarletteAdapter()],
        database=SQLite(str(Path(__file__).parent / "app.db")),
        mode="dev",
        prefix="/api",
        schema_management={"mode": "bootstrap"},
    )
    """
)

_WORKERS = textwrap.dedent(
    """
    from app import api

    api.workers.pool("work", endpoints=["Task.*"], processes={processes}, queue_limit=64)
    """
)

_SERVER = (
    "import sys, uvicorn, app; uvicorn.run(app.api.app, port=int(sys.argv[1]), log_level='error')"
)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _wait_until_ready(server: subprocess.Popen[bytes], url: str) -> None:
    deadline = time.monotonic() + _START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        assert server.poll() is None, "The server stopped while it started."
        try:
            httpx.get(f"{url}/body", timeout=1.0).raise_for_status()
            return
        except httpx.HTTPError:
            time.sleep(0.05)
    raise AssertionError("The server did not become ready.")


def _workers(server: subprocess.Popen[bytes]) -> list[psutil.Process]:
    return [
        child
        for child in psutil.Process(server.pid).children()
        if "spawn_main" in " ".join(child.cmdline())
    ]


async def _load(url: str, seconds: float) -> list[float]:
    latencies: list[float] = []
    end = time.monotonic() + seconds

    async def caller(client: httpx.AsyncClient) -> None:
        while time.monotonic() < end:
            began = time.perf_counter()
            (await client.get(url)).raise_for_status()
            latencies.append(time.perf_counter() - began)

    async with httpx.AsyncClient(timeout=60.0) as client:
        await asyncio.gather(*(caller(client) for _ in range(_CALLERS)))
    return latencies


@pytest.mark.parametrize("processes", [0, 1, 2, 4], ids=["no-pool", "1", "2", "4"])
def test_worker_pool_throughput(tmp_path: Path, processes: int) -> None:
    (tmp_path / "app.py").write_text(_APP, encoding="utf-8")
    if processes:
        (tmp_path / "workers.py").write_text(_WORKERS.format(processes=processes), encoding="utf-8")
    port = _free_port()
    url = f"http://127.0.0.1:{port}/api/tasks"
    started = time.perf_counter()
    server = subprocess.Popen([sys.executable, "-c", _SERVER, str(port)], cwd=tmp_path)
    try:
        _wait_until_ready(server, url)
        start_seconds = time.perf_counter() - started
        print(f"worker_pool processes={processes} start_seconds={start_seconds:.2f}")
        for endpoint in ("work", "body"):
            asyncio.run(_load(f"{url}/{endpoint}", _WARMUP_SECONDS))
            began = time.perf_counter()
            latencies = asyncio.run(_load(f"{url}/{endpoint}", _SECONDS))
            duration = time.perf_counter() - began
            print(
                f"worker_pool processes={processes} endpoint={endpoint} "
                f"calls_per_second={len(latencies) / duration:.1f} "
                f"median_ms={statistics.median(latencies) * 1000:.1f} "
                f"p95_ms={statistics.quantiles(latencies, n=20)[-1] * 1000:.1f}"
            )
        workers = _workers(server)
        assert len(workers) == processes
        for worker in workers:
            uss = worker.memory_full_info().uss
            print(f"worker_pool processes={processes} pid={worker.pid} uss_mb={uss / 2**20:.1f}")
    finally:
        server.terminate()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
