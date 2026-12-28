from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from stackemic.runtime.jobs.contention import JobStoreContended
from stackemic.runtime.jobs.store import JobStore, _JobBoundary
from stackemic.runtime.jobs.write_gate import JobWriteGate


def test_commit_contention_is_reported_as_retryable_store_contention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sqlite_error = sqlite3.OperationalError("database is locked")
    sqlite_error.sqlite_errorcode = 5
    commit_error = OperationalError("COMMIT", None, sqlite_error)
    session = SimpleNamespace(
        commit=Mock(side_effect=commit_error),
        rollback=Mock(),
        close=Mock(),
    )
    connection = SimpleNamespace(close=Mock(), invalidate=Mock())
    monkeypatch.setattr(
        "stackemic.runtime.jobs.store._set_busy_timeout",
        Mock(),
    )
    gate = JobWriteGate()
    assert gate.acquire(0)
    boundary = _JobBoundary(
        connection=connection,
        dbapi_connection=object(),
        previous_busy_timeout_ms=5_000,
        session=session,
        gate=gate,
    )

    with pytest.raises(JobStoreContended, match="writer lock is contended"):
        with boundary:
            pass

    session.rollback.assert_called_once_with()
    session.close.assert_called_once_with()
    connection.close.assert_called_once_with()
    # The boundary gives the write gate back, so the next job store write can start.
    assert gate.acquire(0)


def _store(engine: object, *, busy_timeout: float = 0.05) -> JobStore:
    return JobStore(
        application="gate-tests",
        engine=engine,
        session_factory=sessionmaker(bind=engine),
        sqlite_busy_timeout_seconds=busy_timeout,
        node_id=None,
    )


def _engine(tmp_path: Path, name: str = "gate.db") -> object:
    return create_engine(f"sqlite:///{tmp_path / name}", pool_size=5, max_overflow=0)


def test_a_second_job_store_write_waits_without_a_pooled_connection(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    first, second = _store(engine), _store(engine)

    with first.acquire_boundary():
        assert engine.pool.checkedout() == 1
        started = time.perf_counter()
        with pytest.raises(JobStoreContended, match="another job store write"):
            second.acquire_boundary()
        waited = time.perf_counter() - started
        assert engine.pool.checkedout() == 1
    assert 0.04 <= waited < 1.0
    with second.acquire_boundary():
        assert engine.pool.checkedout() == 1
    assert engine.pool.checkedout() == 0


def test_the_write_gate_never_waits_on_an_event_loop_thread(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    first, second = _store(engine, busy_timeout=5), _store(engine, busy_timeout=5)

    async def run() -> float:
        with first.acquire_boundary():
            started = time.perf_counter()
            with pytest.raises(JobStoreContended):
                second.acquire_boundary()
            return time.perf_counter() - started

    assert asyncio.run(run()) < 0.5


def test_job_stores_on_other_engines_do_not_share_a_write_gate(tmp_path: Path) -> None:
    one, other = _store(_engine(tmp_path, "one.db")), _store(_engine(tmp_path, "other.db"))

    with one.acquire_boundary(), other.acquire_boundary():
        pass


def test_a_failed_begin_gives_the_write_gate_back(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    store = _store(engine, busy_timeout=0.01)
    blocker = engine.connect()
    blocker.exec_driver_sql("BEGIN IMMEDIATE")
    try:
        with pytest.raises(JobStoreContended, match="writer lock is contended"):
            store.acquire_boundary()
    finally:
        blocker.rollback()
        blocker.close()
    assert engine.pool.checkedout() == 0
    with store.acquire_boundary():
        pass


def test_asynchronous_job_store_writes_wait_before_the_thread_hop(tmp_path: Path) -> None:
    engine = _engine(tmp_path)
    store = _store(engine)
    running = 0
    peak = 0

    def write() -> None:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        time.sleep(0.01)
        running -= 1

    async def run() -> None:
        await asyncio.gather(*(store.run_write(write) for _ in range(8)))

    asyncio.run(run())
    assert peak == 1
