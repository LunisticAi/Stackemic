from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from stackemic.mesh.schema import VECTORS_TABLE
from stackemic.runtime.network.vectors import VectorReplica, _CrossLoopLock


async def test_lock_waiters_leave_worker_threads_to_the_holder():
    # The holder runs blocking work in the worker threads of its loop while it holds the lock.
    # Waiters must not take those threads, or the holder never finishes.
    loop = asyncio.get_running_loop()
    executor = ThreadPoolExecutor(max_workers=2)
    loop.set_default_executor(executor)
    lock = _CrossLoopLock()
    done: list[int] = []

    async def write(number: int) -> None:
        async with lock:
            await asyncio.to_thread(lambda: None)
            done.append(number)

    try:
        await asyncio.wait_for(asyncio.gather(*(write(n) for n in range(4))), timeout=5.0)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    assert sorted(done) == [0, 1, 2, 3]


async def test_a_failing_install_waits_before_each_retry():
    runtime = SimpleNamespace(
        app=SimpleNamespace(_stacks=()),
        config=SimpleNamespace(sync_interval_seconds=0.1),
    )
    replica = VectorReplica(runtime, local=None)
    attempts: list[int] = []

    def failing_rows(row_ids):
        attempts.append(len(row_ids))
        raise RuntimeError("the vector index is not reachable")

    replica._rows = failing_rows
    task = asyncio.create_task(replica.run())
    try:
        await asyncio.sleep(0.05)
        replica.applied([SimpleNamespace(table=VECTORS_TABLE.name, row_id="r1")])
        await asyncio.sleep(0.8)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    # Waits of 0.1, 0.2, and 0.4 s: at most five attempts in 0.8 s, never a busy loop.
    assert 2 <= len(attempts) <= 5
