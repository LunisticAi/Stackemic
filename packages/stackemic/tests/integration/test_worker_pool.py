"""Calls get a free worker or a clear error, and a lost worker is replaced."""

from __future__ import annotations

import asyncio
import os
import sys
import textwrap
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from stackemic.core.errors import WorkerPoolBusyError
from stackemic.runtime.workers import pool as pool_module
from stackemic.runtime.workers.declarations import PoolSpec
from stackemic.runtime.workers.pool import (
    PoolCall,
    WorkerPool,
    WorkerPoolStartError,
    _Worker,
)
from stackemic.runtime.workers.source import ApplicationSource

_APP = textwrap.dedent(
    """
    from stackemic import BaseModel, Stack, Stackemic
    from stackemic.databases import SQLite
    from stackemic.schema import Integer, Mapped, mapped_column


    class Note(Stack(BaseModel)):
        __tablename__ = "notes"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)


    api = Stackemic(
        "pool-probe",
        stacks=[Note],
        database=SQLite(),
        mode="dev",
        schema_management={"mode": "bootstrap"},
    )
    """
)

# A test-only operation in place of endpoint handlers.
_ECHO = textwrap.dedent(
    """
    import asyncio
    import os
    import time


    async def echo(channel):
        operation, value = channel.message
        channel.send("handled", os.getpid())
        if operation == "sleep":
            await asyncio.sleep(value)
        elif operation == "crash":
            os._exit(3)
        elif operation == "stubborn":
            deadline = time.monotonic() + value
            while time.monotonic() < deadline:
                try:
                    await asyncio.sleep(0.05)
                except asyncio.CancelledError:
                    pass
        channel.send("committed", value)
    """
)


@pytest.fixture
def probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[ApplicationSource]:
    (tmp_path / "pool_probe_app.py").write_text(_APP, encoding="utf-8")
    (tmp_path / "pool_probe_echo.py").write_text(_ECHO, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    yield ApplicationSource(
        module_name="pool_probe_app", path=os.path.realpath(tmp_path / "pool_probe_app.py")
    )
    sys.modules.pop("pool_probe_echo", None)


@asynccontextmanager
async def _pool(
    source: ApplicationSource, processes: int = 1, **options: Any
) -> AsyncIterator[WorkerPool]:
    import pool_probe_echo  # written by the probe fixture

    spec = PoolSpec(
        "probe",
        "*",
        processes,
        options.get("queue_limit", 64),
        options.get("start_timeout_seconds", 60.0),
    )
    pool = WorkerPool(spec, source, None, runner=pool_probe_echo.echo)
    await pool.start()
    try:
        yield pool
    finally:
        await pool.stop()


async def _ask(call: PoolCall, operation: str, value: Any = None) -> int:
    call.send("call", operation, value)
    kind, values = await call.receive()
    assert kind == "handled"
    return values[0]


async def _call(pool: WorkerPool, operation: str = "echo", value: Any = None) -> int:
    async with pool.lease() as call:
        pid = await _ask(call, operation, value)
        assert await call.receive() == ("committed", (value,))
        return pid


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def _until(condition) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, "condition never held"
        await asyncio.sleep(0.02)


async def test_one_worker_is_reused(probe) -> None:
    async with _pool(probe) as pool:
        assert await _call(pool) == await _call(pool)


async def test_parallel_calls_use_every_worker(probe) -> None:
    async with _pool(probe, 3) as pool:
        pids = await asyncio.gather(*(_call(pool, "sleep", 0.3) for _ in range(3)))
        status = pool.snapshot()

    assert len(set(pids)) == 3
    assert (status["processes"], status["idle"], status["running"], status["queued"]) == (
        3,
        3,
        0,
        0,
    )
    assert status["start_seconds"] > 0
    assert {worker["pid"] for worker in status["workers"]} == set(pids)


async def test_the_queue_is_first_in_first_out(probe) -> None:
    async with _pool(probe) as pool:
        order: list[int] = []

        async def numbered(number: int) -> None:
            async with pool.lease() as call:
                order.append(number)
                await _ask(call, "echo")
                await call.receive()

        async with pool.lease():
            tasks = []
            for number in range(5):
                tasks.append(asyncio.create_task(numbered(number)))
                await _until(lambda: pool.snapshot()["queued"] == number + 1)
        await asyncio.gather(*tasks)

    assert order == [0, 1, 2, 3, 4]


async def test_a_full_queue_and_a_passed_deadline_are_refused(probe) -> None:
    async with _pool(probe, queue_limit=1) as pool:
        async with pool.lease():
            with pytest.raises(WorkerPoolBusyError) as expired:
                async with pool.lease(time.monotonic() + 0.1):
                    raise AssertionError("no worker is free")
            waiting = asyncio.create_task(_call(pool))
            await _until(lambda: pool.snapshot()["queued"] == 1)
            with pytest.raises(WorkerPoolBusyError) as full:
                async with pool.lease():
                    raise AssertionError("no worker is free")
        await waiting

    assert expired.value.details == full.value.details == {"pool": "probe", "retryable": True}
    assert (full.value.status, full.value.code) == (503, "worker_pool_busy")


async def test_a_crash_reaches_the_caller_and_the_worker_is_replaced(probe) -> None:
    async with _pool(probe) as pool:
        async with pool.lease() as call:
            first = await _ask(call, "crash")
            assert await call.receive() == ("closed", ())
        second = await _call(pool)
        status = pool.snapshot()

    assert second != first
    assert status["restarted_total"] == 1


async def _cancel_after_start(pool: WorkerPool, operation: str, value: float) -> int:
    started: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def run() -> None:
        async with pool.lease() as call:
            started.set_result(await _ask(call, operation, value))
            await call.receive()

    task = asyncio.create_task(run())
    pid = await started
    began = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - began < 1.5
    return pid


async def test_a_cancel_that_the_call_obeys_keeps_the_worker(probe) -> None:
    async with _pool(probe) as pool:
        first = await _cancel_after_start(pool, "sleep", 30)
        assert await _call(pool) == first
        assert pool.snapshot()["restarted_total"] == 0


async def test_a_cancel_that_the_call_ignores_replaces_the_worker(probe) -> None:
    async with _pool(probe) as pool:
        first = await _cancel_after_start(pool, "stubborn", 30)
        assert await _call(pool) != first
        assert not _alive(first)


async def test_a_late_cancel_does_not_reach_the_next_call(probe) -> None:
    async with _pool(probe) as pool:
        async with pool.lease() as first:
            await _ask(first, "echo")
            assert (await first.receive())[0] == "committed"
        async with pool.lease() as call:
            await _ask(call, "sleep", 0.3)
            first.send("cancel")
            assert await call.receive() == ("committed", (0.3,))


async def test_a_call_that_ends_while_its_caller_leaves_keeps_the_worker(probe) -> None:
    async with _pool(probe) as pool:
        worker = await pool._acquire(None)
        call = worker.call = PoolCall(worker)
        deliver, leaving = call._deliver, []

        def deliver_while_the_caller_leaves(kind: str, values: tuple[Any, ...]) -> None:
            if kind == "committed":
                thread = threading.Thread(target=pool._give_back, args=(worker, call))
                thread.start()
                leaving.append(thread)
                thread.join(0.3)
            deliver(kind, values)

        call._deliver = deliver_while_the_caller_leaves
        first = await _ask(call, "echo")
        assert (await call.receive())[0] == "committed"
        await asyncio.to_thread(leaving[0].join)
        await asyncio.sleep(2.5)
        assert await _call(pool) == first
        assert pool.snapshot()["restarted_total"] == 0


async def test_a_worker_that_starts_during_the_stop_is_stopped_at_once(
    probe, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[Any] = []
    async with _pool(probe) as pool:

        def start_during_the_stop(owner: WorkerPool, index: int) -> Any:
            worker = _Worker(owner, index)
            owner._stop()
            started.append(worker)
            return worker

        monkeypatch.setattr(pool_module, "_Worker", start_during_the_stop)
        (tmp_path / "pool_probe_app.py").write_text(
            "import time\ntime.sleep(60)\n", encoding="utf-8"
        )
        async with pool.lease() as call:
            await _ask(call, "crash")
            assert (await call.receive())[0] == "closed"
        await _until(lambda: started)
        stopping = time.monotonic()
        await _until(lambda: not started[0].process.is_alive())
        assert time.monotonic() - stopping < 5


async def test_a_failed_start_stops_every_process(probe, tmp_path: Path) -> None:
    (tmp_path / "pool_probe_app.py").write_text("raise RuntimeError('broken')\n", encoding="utf-8")

    with pytest.raises(WorkerPoolStartError, match="probe.*broken"):
        async with _pool(probe, 2):
            raise AssertionError("the pool must not start")


async def test_stop_ends_busy_workers_and_leaves_no_process(probe) -> None:
    async with _pool(probe, 2) as pool:
        pids = [worker["pid"] for worker in pool.snapshot()["workers"]]
        started: asyncio.Future[int] = asyncio.get_running_loop().create_future()

        async def run() -> tuple[str, tuple[Any, ...]]:
            async with pool.lease() as call:
                started.set_result(await _ask(call, "sleep", 30))
                return await call.receive()

        busy = asyncio.create_task(run())
        await started

    assert (await busy)[0] in {"aborted", "closed"}
    assert not any(_alive(pid) for pid in pids)
