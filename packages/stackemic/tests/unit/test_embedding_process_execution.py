from __future__ import annotations

import asyncio
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from _embedding_process_helpers import ControlledEmbedder, PidEmbedder  # noqa: E402
from stackemic.embeddings import (  # noqa: E402
    DeterministicEmbedder,
    EmbeddingError,
    EmbeddingRuntime,
    OpenAIEmbedder,
    ProcessExecution,
    ThreadExecution,
)


def _runtime(embedder, **kwargs) -> EmbeddingRuntime:
    return EmbeddingRuntime({"semantic": embedder}, **kwargs)


@pytest.mark.asyncio
async def test_process_vectors_equal_thread_vectors() -> None:
    texts = ["alpha", "beta", "gamma"]
    runtime = _runtime(DeterministicEmbedder(4, execution=ProcessExecution()))
    try:
        vectors = await runtime.embed("semantic", texts, role="document")
    finally:
        await runtime.stop()

    assert vectors == DeterministicEmbedder(4).embed(texts).vectors


@pytest.mark.asyncio
async def test_embedding_runs_in_another_process() -> None:
    runtime = _runtime(PidEmbedder())
    try:
        vector = (await runtime.embed("semantic", ["x"], role="query"))[0]
    finally:
        await runtime.stop()

    assert int(vector[0]) != os.getpid()


@pytest.mark.asyncio
async def test_query_workers_serve_queries_while_documents_are_blocked(tmp_path: Path) -> None:
    embedder = ControlledEmbedder(
        control_dir=str(tmp_path),
        execution=ProcessExecution(workers=2, query_workers=1),
        batch_size=1,
    )
    runtime = _runtime(embedder)
    try:
        bulk = asyncio.create_task(runtime.embed("semantic", ["block-1"], role="document"))
        for _ in range(500):
            if (tmp_path / "started").exists():
                break
            await asyncio.sleep(0.02)
        assert (tmp_path / "started").exists()
        query = await asyncio.wait_for(runtime.embed("semantic", ["q"], role="query"), 20)
        assert len(query) == 1
        assert not bulk.done()
        (tmp_path / "release").write_text("1")
        await asyncio.wait_for(bulk, 20)
    finally:
        (tmp_path / "release").write_text("1")
        await runtime.stop()


@pytest.mark.asyncio
async def test_idle_worker_process_stops() -> None:
    runtime = _runtime(PidEmbedder(execution=ProcessExecution(idle_stop_seconds=0.2)))
    try:
        await runtime.embed("semantic", ["x"], role="query")
        slot = runtime._schedulers["semantic"].slots[0]
        assert slot.started
        for _ in range(100):
            if not slot.started:
                break
            await asyncio.sleep(0.05)
        assert not slot.started
        assert len(await runtime.embed("semantic", ["y"], role="query")) == 1
        assert slot.started
    finally:
        await runtime.stop()


@pytest.mark.asyncio
async def test_memory_limit_restarts_the_process_after_every_batch() -> None:
    runtime = _runtime(PidEmbedder(execution=ProcessExecution(memory_limit_mb=1)))
    try:
        first = await runtime.embed("semantic", ["a"], role="query")
        second = await runtime.embed("semantic", ["b"], role="query")
    finally:
        await runtime.stop()

    assert first[0][0] != second[0][0]


@pytest.mark.asyncio
async def test_worker_crash_fails_the_chunk_and_the_next_call_succeeds(tmp_path: Path) -> None:
    runtime = _runtime(ControlledEmbedder(control_dir=str(tmp_path)))
    try:
        with pytest.raises(EmbeddingError) as error:
            await runtime.embed("semantic", ["crash"], role="query")
        assert error.value.code == "embedding_worker_failed"
        assert len(await runtime.embed("semantic", ["fine"], role="query")) == 1
    finally:
        await runtime.stop()


def _worker_inits(control: Path) -> int:
    """Embedder constructions in worker processes; the test process builds one more."""

    path = control / "inits"
    pids = path.read_text().split() if path.exists() else []
    return sum(1 for pid in pids if int(pid) != os.getpid())


async def _pid(runtime: EmbeddingRuntime, text: str, role: str = "query") -> int:
    return int((await runtime.embed("semantic", [text], role=role))[0][0])


@pytest.mark.asyncio
async def test_sequential_queries_reuse_the_started_query_worker(tmp_path: Path) -> None:
    runtime = _runtime(
        ControlledEmbedder(
            control_dir=str(tmp_path), execution=ProcessExecution(workers=5, query_workers=1)
        )
    )
    try:
        warm = await _pid(runtime, "warm-up")
        pids = [await _pid(runtime, f"query {index}") for index in range(20)]
    finally:
        await runtime.stop()

    assert set(pids) == {warm}
    assert _worker_inits(tmp_path) == 1


@pytest.mark.asyncio
async def test_queries_prefer_the_query_worker_over_an_idle_started_shared_worker(
    tmp_path: Path,
) -> None:
    runtime = _runtime(
        ControlledEmbedder(
            control_dir=str(tmp_path), execution=ProcessExecution(workers=3, query_workers=1)
        )
    )
    try:
        query_pid = await _pid(runtime, "warm-up")
        document_pid = await _pid(runtime, "document", role="document")
        pids = [await _pid(runtime, f"query {index}") for index in range(10)]
    finally:
        await runtime.stop()

    assert document_pid != query_pid
    assert set(pids) == {query_pid}
    assert _worker_inits(tmp_path) == 2


@pytest.mark.asyncio
async def test_a_query_waits_for_the_busy_query_worker_instead_of_a_cold_worker(
    tmp_path: Path,
) -> None:
    runtime = _runtime(
        ControlledEmbedder(
            control_dir=str(tmp_path),
            execution=ProcessExecution(workers=3, query_workers=1),
            batch_size=1,
        )
    )
    try:
        first = asyncio.create_task(runtime.embed("semantic", ["block-query"], role="query"))
        for _ in range(500):
            if (tmp_path / "started").exists():
                break
            await asyncio.sleep(0.02)
        assert (tmp_path / "started").exists()
        second = asyncio.create_task(runtime.embed("semantic", ["next"], role="query"))
        await asyncio.sleep(0.5)
        assert not second.done()
        (tmp_path / "release").write_text("1")
        vectors = await asyncio.wait_for(asyncio.gather(first, second), 20)
    finally:
        (tmp_path / "release").write_text("1")
        await runtime.stop()

    assert vectors[0][0][0] == vectors[1][0][0]
    assert _worker_inits(tmp_path) == 1


@pytest.mark.asyncio
async def test_query_worker_stays_started_while_idle_shared_workers_stop(tmp_path: Path) -> None:
    runtime = _runtime(
        ControlledEmbedder(
            control_dir=str(tmp_path),
            execution=ProcessExecution(workers=2, query_workers=1, idle_stop_seconds=0.2),
        )
    )
    try:
        query_pid = await _pid(runtime, "warm-up")
        await _pid(runtime, "document", role="document")
        query_slot, shared_slot = runtime._schedulers["semantic"].slots
        for _ in range(100):
            if not shared_slot.started:
                break
            await asyncio.sleep(0.05)
        assert not shared_slot.started
        assert query_slot.started
        assert await _pid(runtime, "after idle") == query_pid
    finally:
        await runtime.stop()

    assert _worker_inits(tmp_path) == 2


@pytest.mark.asyncio
async def test_after_idle_stop_the_next_queries_start_one_process(tmp_path: Path) -> None:
    runtime = _runtime(
        ControlledEmbedder(
            control_dir=str(tmp_path),
            execution=ProcessExecution(workers=3, idle_stop_seconds=0.2),
            batch_size=1,
        )
    )
    try:
        await runtime.embed("semantic", ["a", "bb", "ccc"], role="document")
        slots = runtime._schedulers["semantic"].slots
        for _ in range(100):
            if not any(slot.started for slot in slots):
                break
            await asyncio.sleep(0.05)
        assert not any(slot.started for slot in slots)
        before = _worker_inits(tmp_path)
        pids = {await _pid(runtime, f"query {index}") for index in range(10)}
    finally:
        await runtime.stop()

    assert len(pids) == 1
    assert _worker_inits(tmp_path) == before + 1


def _loads(control: Path) -> list[int]:
    """Process ids of the workers that loaded the model, in load order."""

    path = control / "loads"
    return [int(pid) for pid in path.read_text().split()] if path.exists() else []


def _warm_runtime(
    control: Path, *, load_seconds: float = 0.0, batch_size: int = 32, **execution
) -> EmbeddingRuntime:
    options = {"workers": 2, "query_workers": 1, **execution}
    return _runtime(
        ControlledEmbedder(
            control_dir=str(control),
            load_seconds=load_seconds,
            batch_size=batch_size,
            execution=ProcessExecution(**options),
        )
    )


async def _wait_for_file(path: Path) -> None:
    for _ in range(500):
        if path.exists():
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"{path} was not written")


@pytest.mark.asyncio
async def test_warm_loads_the_query_worker_so_the_first_query_does_not_wait(
    tmp_path: Path,
) -> None:
    runtime = _warm_runtime(tmp_path, load_seconds=2.0)
    try:
        assert not runtime.query_ready("semantic")
        await runtime.warm("semantic")
        assert runtime.query_ready("semantic")
        started = time.perf_counter()
        pid = await _pid(runtime, "first query")
        elapsed = time.perf_counter() - started
    finally:
        await runtime.stop()

    assert elapsed < 1.5
    assert _loads(tmp_path) == [pid]
    assert _worker_inits(tmp_path) == 1


@pytest.mark.asyncio
async def test_warm_loads_the_query_worker_when_a_document_worker_already_runs(
    tmp_path: Path,
) -> None:
    runtime = _warm_runtime(tmp_path)
    try:
        document_pid = await _pid(runtime, "document", role="document")
        await runtime.warm("semantic")
        query_pid = await _pid(runtime, "query")
    finally:
        await runtime.stop()

    assert query_pid != document_pid
    assert _loads(tmp_path) == [query_pid]


@pytest.mark.asyncio
async def test_warm_while_a_document_batch_runs_loads_the_query_worker(tmp_path: Path) -> None:
    runtime = _warm_runtime(tmp_path, batch_size=1)
    try:
        bulk = asyncio.create_task(runtime.embed("semantic", ["block-1"], role="document"))
        await _wait_for_file(tmp_path / "started")
        await asyncio.wait_for(runtime.warm("semantic"), 20)
        assert runtime.query_ready("semantic")
        assert not bulk.done()
        (tmp_path / "release").write_text("1")
        document_pid = int((await asyncio.wait_for(bulk, 20))[0][0])
    finally:
        (tmp_path / "release").write_text("1")
        await runtime.stop()

    assert len(_loads(tmp_path)) == 1
    assert _loads(tmp_path)[0] != document_pid


@pytest.mark.asyncio
async def test_concurrent_and_repeated_warm_ups_load_the_model_once(tmp_path: Path) -> None:
    runtime = _warm_runtime(tmp_path, load_seconds=0.5)
    try:
        _, _, query = await asyncio.gather(
            runtime.warm("semantic"),
            runtime.warm(),
            runtime.embed("semantic", ["during the warm-up"], role="query"),
        )
        await runtime.warm("semantic")
        counters = runtime.stats().by_embedding["semantic"]
    finally:
        await runtime.stop()

    assert _loads(tmp_path) == [int(query[0][0])]
    assert _worker_inits(tmp_path) == 1
    assert counters.warm_ups == 1
    assert counters.warm_up_seconds >= 0.5


@pytest.mark.asyncio
async def test_without_query_only_workers_a_query_waits_for_the_warming_worker(
    tmp_path: Path,
) -> None:
    runtime = _warm_runtime(tmp_path, load_seconds=1.0, query_workers=0)
    try:
        warming = asyncio.create_task(runtime.warm("semantic"))
        first_slot = runtime._schedulers["semantic"].slots[0]
        for _ in range(250):
            if first_slot.started:
                break
            await asyncio.sleep(0.02)
        assert first_slot.started and not warming.done()
        query = await asyncio.wait_for(
            runtime.embed("semantic", ["during the warm-up"], role="query"), 20
        )
        await warming
        assert runtime.query_ready("semantic")
    finally:
        await runtime.stop()

    assert _loads(tmp_path) == [int(query[0][0])]
    assert _worker_inits(tmp_path) == 1


@pytest.mark.asyncio
async def test_warm_on_start_loads_the_query_worker_in_the_background(tmp_path: Path) -> None:
    runtime = _warm_runtime(tmp_path, load_seconds=1.0, warm_on_start=True)
    try:
        started = time.perf_counter()
        await runtime.start()
        start_seconds = time.perf_counter() - started
        await runtime.warm("semantic")
        started = time.perf_counter()
        pid = await _pid(runtime, "first query")
        query_seconds = time.perf_counter() - started
    finally:
        await runtime.stop()

    assert start_seconds < 1.0
    assert query_seconds < 0.5
    assert _loads(tmp_path) == [pid]


@pytest.mark.asyncio
async def test_a_failed_warm_up_keeps_the_provider_code_and_the_next_warm_up_retries(
    tmp_path: Path,
) -> None:
    (tmp_path / "fail-load").write_text("1")
    runtime = _warm_runtime(tmp_path)
    try:
        with pytest.raises(EmbeddingError) as error:
            await runtime.warm("semantic")
        query_slot = runtime._schedulers["semantic"].slots[0]
        assert not query_slot.started
        assert not runtime.query_ready("semantic")
        (tmp_path / "fail-load").unlink()
        await runtime.warm("semantic")
        assert runtime.query_ready("semantic")
        counters = runtime.stats().by_embedding["semantic"]
    finally:
        await runtime.stop()

    assert error.value.code == "embedding_auth_failed"
    assert (counters.errors, counters.warm_ups) == (1, 1)
    assert len(_loads(tmp_path)) == 1


@pytest.mark.asyncio
async def test_query_ready_turns_false_when_the_query_worker_dies(tmp_path: Path) -> None:
    runtime = _warm_runtime(tmp_path)
    try:
        await runtime.warm("semantic")
        with pytest.raises(EmbeddingError) as error:
            await runtime.embed("semantic", ["crash"], role="query")
        assert error.value.code == "embedding_worker_failed"
        assert not runtime.query_ready("semantic")
        await asyncio.sleep(0.3)
        assert not runtime.query_ready("semantic")
    finally:
        await runtime.stop()

    assert len(_loads(tmp_path)) == 1


@pytest.mark.asyncio
async def test_a_memory_limit_restart_loads_the_query_worker_again(tmp_path: Path) -> None:
    runtime = _warm_runtime(tmp_path, memory_limit_mb=1)
    try:
        await runtime.warm("semantic")
        first = await _pid(runtime, "first")
        for _ in range(400):
            if runtime.query_ready("semantic") and len(_loads(tmp_path)) == 2:
                break
            await asyncio.sleep(0.05)
        loads = _loads(tmp_path)
        second = await _pid(runtime, "second")
    finally:
        await runtime.stop()

    assert loads == [first, second]
    assert first != second


@pytest.mark.parametrize("execution", [ProcessExecution, ThreadExecution])
def test_warm_on_start_must_be_a_bool(execution) -> None:
    with pytest.raises(ValueError):
        execution(warm_on_start=1)


def test_embedder_that_cannot_spawn_fails_at_runtime_construction() -> None:
    class Spawning(OpenAIEmbedder):
        @property
        def execution(self):
            return ProcessExecution()

    embedder = Spawning(model="m", revision="r", dimensions=2, client=object())
    with pytest.raises(EmbeddingError) as error:
        _runtime(embedder)
    assert error.value.code == "embedding_not_spawnable"


def test_thread_execution_does_not_call_spec() -> None:
    class NoSpec(DeterministicEmbedder):
        def spec(self):
            raise AssertionError("spec must not be called for thread execution")

    _runtime(NoSpec(3, execution=ThreadExecution()))
