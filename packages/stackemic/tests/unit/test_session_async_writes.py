"""Session.aflush() and Session.acommit() wait for the SQLite lock without stalling a serving loop."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from stackemic.core.session import Session
from stackemic.core.session.commit import use_managed_commit_controller
from stackemic.databases import SQLite
from stackemic.databases.pool import mark_serving_loop
from stackemic.databases.sqlite_locks import is_sqlite_busy_error

LOGGER = "stackemic.databases.sqlite"


class _Base(DeclarativeBase):
    pass


class _Item(_Base):
    __tablename__ = "items"

    id: Mapped[int] = mapped_column(primary_key=True)
    value: Mapped[str]


def _runtime(tmp_path: Path, **options):
    runtime = SQLite(str(tmp_path / "writes.db"), journal_mode="wal", **options).build()
    _Base.metadata.create_all(runtime.engine)
    return runtime


def _hold_write_lock(path: Path) -> sqlite3.Connection:
    holder = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("INSERT INTO items (value) VALUES ('held')")
    return holder


async def _watch_loop(stop: asyncio.Event, gaps: list[float]) -> None:
    last = time.monotonic()
    while not stop.is_set():
        await asyncio.sleep(0.01)
        now = time.monotonic()
        gaps.append(now - last)
        last = now


async def _write_while_locked(tmp_path: Path, runtime, write) -> tuple[float, float]:
    """Run ``write`` while another connection holds the write lock for 0.5 s.

    Returns the wait of the write and the longest stall of the loop during the wait.
    """

    stop = asyncio.Event()
    gaps: list[float] = []
    with closing(_hold_write_lock(tmp_path / "writes.db")) as holder:
        releaser = threading.Timer(0.5, holder.commit)
        releaser.start()
        watcher = asyncio.create_task(_watch_loop(stop, gaps))
        started = time.monotonic()
        try:
            await write()
        finally:
            waited = time.monotonic() - started
            stop.set()
            await watcher
            releaser.join()
    return waited, max(gaps, default=0.0)


async def test_aflush_on_a_serving_loop_waits_for_the_lock_in_a_worker_thread(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=30)
    mark_serving_loop()
    session = runtime.session_local()
    try:
        with Session.use(session):
            Session.add(_Item(value="flushed"))

            waited, stall = await _write_while_locked(tmp_path, runtime, Session.aflush)

            assert not session.new
            Session.commit()
    finally:
        session.close()
    assert waited >= 0.4
    assert stall < 0.2
    with runtime.session_local() as check:
        assert sorted(item.value for item in check.query(_Item)) == ["flushed", "held"]
    runtime.engine.dispose()


async def test_acommit_on_a_serving_loop_waits_for_the_lock_in_a_worker_thread(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=30)
    mark_serving_loop()
    session = runtime.session_local()
    try:
        with Session.use(session):
            Session.add(_Item(value="committed"))

            waited, stall = await _write_while_locked(tmp_path, runtime, Session.acommit)
    finally:
        session.close()
    assert waited >= 0.4
    assert stall < 0.2
    with runtime.session_local() as check:
        assert sorted(item.value for item in check.query(_Item)) == ["committed", "held"]
    runtime.engine.dispose()


async def test_aflush_off_a_serving_loop_runs_in_the_calling_thread(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5)
    flushed_on: list[int] = []
    session = runtime.session_local()
    event.listen(session, "before_flush", lambda *_: flushed_on.append(threading.get_ident()))
    try:
        with Session.use(session):
            Session.add(_Item(value="direct"))
            await Session.aflush()
    finally:
        session.rollback()
        session.close()
    assert flushed_on == [threading.get_ident()]
    runtime.engine.dispose()


async def test_aflush_raises_with_the_lock_report_when_the_busy_timeout_is_used_up(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=0.3)
    mark_serving_loop()
    caplog.set_level(logging.WARNING, logger=LOGGER)
    session = runtime.session_local()
    try:
        with closing(_hold_write_lock(tmp_path / "writes.db")) as holder:
            with Session.use(session):
                Session.add(_Item(value="late"))
                started = time.monotonic()
                with pytest.raises(OperationalError) as locked:
                    await Session.aflush()
                waited = time.monotonic() - started
            holder.rollback()
    finally:
        session.rollback()
        session.close()
    assert is_sqlite_busy_error(locked.value)
    assert waited >= 0.25
    messages = [r.getMessage() for r in caplog.records if "database is locked" in r.getMessage()]
    assert len(messages) == 1
    assert "INSERT INTO items" in messages[0]
    assert "no open transaction in this process" in messages[0]
    runtime.engine.dispose()


async def test_acommit_goes_through_the_managed_commit_controller() -> None:
    calls: list[tuple[str, bool]] = []

    class Database:
        def commit(self) -> None:
            calls.append(("direct", False))

    class Controller:
        def __init__(self, db) -> None:
            self.db = db

        def can_commit_explicitly(self, *, nested: bool) -> bool:
            return True

        def commit_explicitly(self, *, nested: bool) -> None:
            calls.append(("sync", nested))

        async def commit_explicitly_async(self, *, nested: bool) -> None:
            calls.append(("async", nested))

    database = Database()
    with use_managed_commit_controller(Controller(database)), Session.use(database):
        await Session.acommit()
    assert calls == [("async", False)]


async def test_acommit_in_a_durable_job_boundary_only_flushes() -> None:
    from stackemic.runtime.jobs.execution import _BoundaryCommitController

    calls: list[str] = []

    class Database:
        def flush(self) -> None:
            calls.append("flush")

        def commit(self) -> None:
            calls.append("commit")

    database = Database()
    with use_managed_commit_controller(_BoundaryCommitController(database)), Session.use(database):
        await Session.acommit()
    assert calls == ["flush"]


async def test_aflush_and_acommit_await_an_async_session() -> None:
    calls: list[str] = []

    class AsyncDatabase:
        async def flush(self) -> None:
            calls.append("flush")

        async def commit(self) -> None:
            calls.append("commit")

    mark_serving_loop()
    with Session.use(AsyncDatabase()):
        await Session.aflush()
        await Session.acommit()
    assert calls == ["flush", "commit"]


async def test_aflush_requires_a_bound_session() -> None:
    with Session.use(None):
        with pytest.raises(RuntimeError, match="No Session bound"):
            await Session.aflush()
