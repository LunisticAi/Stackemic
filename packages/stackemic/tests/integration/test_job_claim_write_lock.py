"""A claim reads its candidate before it takes the SQLite writer lock.

The claim reads the saturated operations and the oldest claimable job without a transaction.
Only the conditional UPDATE of that job and the INSERT of its attempt run under
``BEGIN IMMEDIATE``. A thread that stops while it reads therefore blocks no other writer, and
the conditional UPDATE refuses a candidate that changed after the read.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from sqlalchemy import create_engine, event, func, select, update
from sqlalchemy.orm import sessionmaker
from stackemic import BaseModel, JobsConfig, SchemaManagementConfig, Stack, Stackemic, job
from stackemic.databases import SQLite
from stackemic.runtime.boot.app.lifespan import build_lifespan_context
from stackemic.runtime.jobs.schema import JOB_ATTEMPTS_TABLE, JOBS_TABLE, job_schema_tables
from stackemic.runtime.jobs.store import JobStore

from ._network_helpers import NETWORK_TEST_ACCESS, eventually

RUNS: list[str] = []
STALL_SECONDS = 10.0


class ClaimProbe(Stack(BaseModel)):
    __tablename__ = "claim_probes"

    @job(max_running=1)
    async def work(self) -> None:
        RUNS.append("work")
        async with self.job.finish("succeeded", "worked", {}):
            pass


def _store(engine, *, busy_timeout: float = 1.0) -> JobStore:
    return JobStore(
        application="app",
        engine=engine,
        session_factory=sessionmaker(bind=engine),
        sqlite_busy_timeout_seconds=busy_timeout,
        node_id=None,
    )


def _database(tmp_path: Path):
    path = tmp_path / "jobs.db"
    engine = create_engine(f"sqlite:///{path}")
    for table in job_schema_tables():
        table.create(engine)
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("CREATE TABLE other_writes (value TEXT)")
        connection.commit()
    return path, engine


def _enqueue(store: JobStore, key: str, operation: str = "drain") -> str:
    with store._session_factory() as session:
        handle = store.enqueue(
            session,
            operation=operation,
            payload={},
            idempotency_key=key,
            max_attempts=3,
            request_id=None,
        )
        session.commit()
    return handle.id


def _write_from_another_process(path: Path, *, busy_timeout: float) -> None:
    """Write as another process does: its own connection, its own short busy timeout."""

    with closing(sqlite3.connect(path, timeout=busy_timeout, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        other.execute("CREATE TABLE IF NOT EXISTS other_writes (value TEXT)")
        other.execute("INSERT INTO other_writes (value) VALUES ('written')")
        other.execute("COMMIT")


def _running(engine) -> list[tuple[str, int]]:
    with engine.connect() as connection:
        return [
            (row.id, row.attempt)
            for row in connection.execute(
                select(JOBS_TABLE.c.id, JOBS_TABLE.c.attempt).where(JOBS_TABLE.c.state == "running")
            )
        ]


def _attempts(engine) -> int:
    with engine.connect() as connection:
        return int(
            connection.execute(select(func.count()).select_from(JOB_ATTEMPTS_TABLE)).scalar()
        )


def _stall_reads_on(monkeypatch, thread_name: str):
    """Stop the reads of a claim on `thread_name` until the test releases them."""

    reading, release = threading.Event(), threading.Event()
    original = JobStore._saturated_operations

    def stalled(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        if threading.current_thread().name == thread_name and not reading.is_set():
            reading.set()
            release.wait(STALL_SECONDS)
        return result

    monkeypatch.setattr(JobStore, "_saturated_operations", stalled)
    return reading, release


def test_a_claim_that_stops_while_it_reads_blocks_no_writer(tmp_path, monkeypatch) -> None:
    path, engine = _database(tmp_path)
    store = _store(engine, busy_timeout=0.05)
    _enqueue(store, "drain-1")
    reading, release = _stall_reads_on(monkeypatch, "claimer")
    claims = []
    claimer = threading.Thread(
        target=lambda: claims.append(
            store.claim(worker_id="w", lease_seconds=60, running_limits={"drain": 1})
        ),
        name="claimer",
    )
    claimer.start()
    try:
        assert reading.wait(5)
        started = time.perf_counter()
        _write_from_another_process(path, busy_timeout=1.0)
        # The job store write gate of this process is free too.
        with store.acquire_boundary():
            pass
        assert time.perf_counter() - started < STALL_SECONDS / 2
    finally:
        release.set()
        claimer.join(10)
    assert len(claims) == 1 and claims[0] is not None
    assert claims[0].operation == "drain"
    assert _attempts(engine) == 1
    engine.dispose()


def test_two_processes_that_read_the_same_job_claim_it_once(tmp_path, monkeypatch) -> None:
    _path, engine = _database(tmp_path)
    other_engine = create_engine(engine.url)
    stores = {"first": _store(engine), "second": _store(other_engine)}
    job_id = _enqueue(stores["first"], "drain-1")
    both_read = threading.Barrier(2, timeout=5)
    waited: set[str] = set()
    original = JobStore._saturated_operations

    def meet_after_the_read(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        name = threading.current_thread().name
        if name not in waited:
            waited.add(name)
            both_read.wait()
        return result

    monkeypatch.setattr(JobStore, "_saturated_operations", meet_after_the_read)
    results: dict[str, object] = {}

    def claim(name: str) -> None:
        results[name] = stores[name].claim(
            worker_id=name, lease_seconds=60, running_limits={"drain": 1}
        )

    threads = [threading.Thread(target=claim, args=(name,), name=name) for name in stores]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    claimed = [result for result in results.values() if result is not None]
    assert len(results) == 2
    assert len(claimed) == 1
    assert claimed[0].id == job_id and claimed[0].attempt == 1
    assert _running(engine) == [(job_id, 1)]
    assert _attempts(engine) == 1
    engine.dispose()
    other_engine.dispose()


def test_a_claim_from_a_stale_read_takes_nothing(tmp_path) -> None:
    _path, engine = _database(tmp_path)
    other_engine = create_engine(engine.url)
    store, other = _store(engine), _store(other_engine)
    first = _enqueue(store, "drain-1")
    second = _enqueue(store, "drain-2")
    limits = {"drain": 1}
    now = time.time() + 1

    stale = store.claim_candidate(limits, now)
    assert stale is not None and stale["id"] == first
    taken = other.claim(worker_id="other", lease_seconds=60, now=now, running_limits=limits)
    assert taken is not None and taken.id == first
    # The job is running now: the stale read claims nothing.
    assert (
        store.claim_from(stale, worker_id="w", lease_seconds=60, now=now, running_limits=limits)
        is None
    )

    # A read without the limit sees the second job; the limit still holds at the write.
    unlimited = store.claim_candidate({}, now)
    assert unlimited is not None and unlimited["id"] == second
    assert (
        store.claim_from(unlimited, worker_id="w", lease_seconds=60, now=now, running_limits=limits)
        is None
    )

    # The first job goes back to retry after its attempt: a read from before that attempt is stale.
    with other_engine.begin() as connection:
        connection.execute(
            update(JOBS_TABLE)
            .where(JOBS_TABLE.c.id == first)
            .values(state="retry", lease_owner=None, lease_token=None, lease_expires_at=None)
        )
    assert (
        store.claim_from(stale, worker_id="w", lease_seconds=60, now=now, running_limits=limits)
        is None
    )
    fresh = store.claim(worker_id="w", lease_seconds=60, now=now, running_limits=limits)
    assert fresh is not None and fresh.id == first and fresh.attempt == 2
    assert _attempts(engine) == 2
    engine.dispose()
    other_engine.dispose()


def _build(tmp_path: Path) -> Stackemic:
    # WAL, as a deployment with concurrent writers runs: readers never block a commit.
    return Stackemic(
        "claims",
        stacks=[ClaimProbe],
        database=SQLite(str(tmp_path / "claims.db"), journal_mode="wal"),
        network=None,
        mode="dev",
        schema_management=SchemaManagementConfig(mode="bootstrap"),
        project_root=tmp_path,
        access=NETWORK_TEST_ACCESS,
        jobs=JobsConfig(poll_interval_seconds=0.05),
    )


def _states(app, ids: list[str]) -> list[str | None]:
    statuses = [app.jobs.get(job_id) for job_id in ids]
    return [status.state if status is not None else None for status in statuses]


async def test_a_running_app_keeps_writing_while_its_claim_read_stalls(
    tmp_path, monkeypatch
) -> None:
    RUNS.clear()
    app = _build(tmp_path)
    reading, release = _stall_reads_on(monkeypatch, "AnyIO worker thread")
    store = app.jobs._store
    try:
        async with build_lifespan_context(app)(app.app):
            [operation] = [op for op in app.jobs.operation_ids() if op.endswith("work")]
            first = await asyncio.to_thread(_enqueue, store, "first", operation)
            assert await asyncio.to_thread(reading.wait, 5)

            started = time.perf_counter()
            second = await asyncio.wait_for(
                asyncio.to_thread(_enqueue, store, "second", operation), 4
            )
            # An asynchronous job store write of the same loop, as a heartbeat or a finish.
            await asyncio.wait_for(store.run_write(lambda: _empty_write(store)), 4)
            await asyncio.to_thread(
                _write_from_another_process, tmp_path / "claims.db", busy_timeout=1.0
            )
            assert time.perf_counter() - started < STALL_SECONDS / 2
            assert RUNS == []

            release.set()
            await eventually(lambda: _states(app, [first, second]) == ["succeeded"] * 2, 10)
        assert RUNS == ["work", "work"]
    finally:
        release.set()
        app.database_runtime.engine.dispose()


def _empty_write(store: JobStore) -> None:
    with store.acquire_boundary():
        pass


async def test_a_claim_transaction_of_a_running_app_runs_no_read(tmp_path) -> None:
    RUNS.clear()
    app = _build(tmp_path)
    engine = app.database_runtime.engine
    open_writes: dict[int, list[str]] = {}
    transactions: list[list[str]] = []

    def record(connection, _cursor, statement, *_args) -> None:
        key = id(connection.connection.info)
        head = " ".join(statement.split())
        if head.startswith("BEGIN IMMEDIATE"):
            open_writes[key] = [head]
        elif key in open_writes:
            open_writes[key].append(head)

    def close(connection) -> None:
        statements = open_writes.pop(id(connection.connection.info), None)
        if statements is not None:
            transactions.append(statements)

    event.listen(engine, "before_cursor_execute", record)
    event.listen(engine, "commit", close)
    event.listen(engine, "rollback", close)
    store = app.jobs._store
    try:
        async with build_lifespan_context(app)(app.app):
            [operation] = [op for op in app.jobs.operation_ids() if op.endswith("work")]
            ids = [
                await asyncio.to_thread(_enqueue, store, f"job-{index}", operation)
                for index in range(5)
            ]
            await eventually(lambda: _states(app, ids) == ["succeeded"] * len(ids), 30)
    finally:
        event.remove(engine, "before_cursor_execute", record)
        event.remove(engine, "commit", close)
        event.remove(engine, "rollback", close)
        engine.dispose()
    claims = [
        statements
        for statements in transactions
        if any(s.startswith("INSERT INTO _stackemic_job_attempts") for s in statements)
    ]
    assert len(claims) == 5
    for statements in claims:
        # The lock covers the conditional UPDATE and the attempt INSERT; every read ran before.
        assert [s.split(" ")[0] for s in statements] == ["BEGIN", "UPDATE", "INSERT"], statements
        assert statements[1].startswith("UPDATE _stackemic_jobs SET state=?")
