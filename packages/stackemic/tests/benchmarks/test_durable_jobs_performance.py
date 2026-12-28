from __future__ import annotations

import json
import sqlite3
import statistics
import time
import tracemalloc
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Callable

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from stackemic.runtime.jobs.context import JobCancellationRequested
from stackemic.runtime.jobs.schema import job_schema_tables
from stackemic.runtime.jobs.store import JobStore

pytestmark = pytest.mark.benchmark


def _percentile(values: list[float], percentile: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * percentile))]


def _summary(values: list[float]) -> dict[str, float]:
    return {
        "median_ms": statistics.median(values) * 1000,
        "p95_ms": _percentile(values, 0.95) * 1000,
        "p99_ms": _percentile(values, 0.99) * 1000,
    }


def _timed(call: Callable[[], None]) -> float:
    started = time.perf_counter()
    call()
    return time.perf_counter() - started


def _store(path: Path) -> tuple[JobStore, sessionmaker]:
    engine = create_engine(
        f"sqlite:///{path}",
        connect_args={"timeout": 30},
    )
    for table in job_schema_tables():
        table.create(engine, checkfirst=True)
    factory = sessionmaker(bind=engine)
    return (
        JobStore(
            application="bench",
            engine=engine,
            session_factory=factory,
            sqlite_busy_timeout_seconds=30,
            node_id=None,
        ),
        factory,
    )


def _enqueue(store: JobStore, factory: sessionmaker, key: str) -> str:
    with factory() as session:
        handle = store.enqueue(
            session,
            operation="bench.jobs:run",
            payload={"key": key},
            idempotency_key=key,
            max_attempts=1,
            request_id=None,
        )
        session.commit()
        return handle.id


def test_durable_job_protocol_benchmarks(tmp_path: Path) -> None:
    store, factory = _store(tmp_path / "durable-job-benchmark.db")
    with closing(sqlite3.connect(tmp_path / "durable-job-benchmark.db")) as connection, connection:
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]

    unary: list[float] = []
    for index in range(250):

        def cycle(index: int = index) -> None:
            _enqueue(store, factory, f"unary:{index}")
            claim = store.claim(worker_id="bench", lease_seconds=60)
            assert claim is not None
            with store.acquire_boundary() as session:
                plan = store.prepare_checkpoint(
                    session,
                    claim,
                    key="terminal",
                    payload={},
                    max_bytes=65_536,
                    kind="terminal",
                    outcome="succeeded",
                )
                store.commit_checkpoint(session, claim, plan, lease_seconds=60)

        unary.append(_timed(cycle))

    checkpoint_latency: dict[int, dict[str, float]] = {}
    for concurrency in (1, 10, 100):
        claims = []
        for index in range(concurrency):
            _enqueue(store, factory, f"checkpoint:{concurrency}:{index}")
            claim = store.claim(worker_id=f"checkpoint-{index}", lease_seconds=300)
            assert claim is not None
            claims.append(claim)

        def checkpoint(index: int) -> float:
            claim = claims[index]

            def commit() -> None:
                with store.acquire_boundary() as session:
                    plan = store.prepare_checkpoint(
                        session,
                        claim,
                        key="one",
                        payload={"index": index},
                        max_bytes=65_536,
                    )
                    store.commit_checkpoint(session, claim, plan, lease_seconds=300)

            return _timed(commit)

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            values = list(pool.map(checkpoint, range(concurrency)))
        checkpoint_latency[concurrency] = _summary(values)

    idle_claims = []
    for index in range(1_000):
        _enqueue(store, factory, f"heartbeat:{index}")
        claim = store.claim(worker_id=f"heartbeat-{index}", lease_seconds=300)
        assert claim is not None
        idle_claims.append(claim)
    heartbeat_seconds = _timed(
        lambda: [store.heartbeat(claim, lease_seconds=300) for claim in idle_claims]
    )

    _enqueue(store, factory, "sequential")
    sequential = store.claim(worker_id="sequential", lease_seconds=3_600)
    assert sequential is not None
    sequential_latencies: list[float] = []
    for sequence in range(10_000):

        def commit(sequence: int = sequence) -> None:
            with store.acquire_boundary() as session:
                plan = store.prepare_checkpoint(
                    session,
                    sequential,
                    key=f"checkpoint:{sequence}",
                    payload={"sequence": sequence},
                    max_bytes=65_536,
                    expected_sequence=sequence,
                )
                store.commit_checkpoint(session, sequential, plan, lease_seconds=3_600)

        sequential_latencies.append(_timed(commit))

    tracemalloc.start()
    for index in range(100_000):
        chunk = {"offset": index, "text": "x" * 64}
        if index % 1_000 == 0:
            json.dumps(chunk)
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    cancellation_latencies: list[float] = []
    for index in range(100):
        job_id = _enqueue(store, factory, f"cancel:{index}")
        claim = store.claim(worker_id=f"cancel-{index}", lease_seconds=300)
        assert claim is not None

        def cancel_and_detect() -> None:
            store.cancel(job_id, reason="bench")
            with pytest.raises(JobCancellationRequested):
                store.probe_cancellation(claim)

        cancellation_latencies.append(_timed(cancel_and_detect))

    report = {
        "journal_mode": journal_mode,
        "enqueue_claim_terminal": _summary(unary),
        "enqueue_claim_terminal_per_second": len(unary) / sum(unary),
        "checkpoint_latency": checkpoint_latency,
        "heartbeat_1000_seconds": heartbeat_seconds,
        "sequential_10000": _summary(sequential_latencies),
        "stream_100000_peak_bytes": peak_bytes,
        "cancellation_detection": _summary(cancellation_latencies),
    }
    print("DURABLE_JOB_BENCHMARK=" + json.dumps(report, sort_keys=True))
    assert peak_bytes < 2_000_000
