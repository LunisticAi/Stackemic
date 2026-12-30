"""On a serving event loop a synchronous SQLite write warns and waits, or is refused on request.

A busy error names the transactions that hold the lock.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import sqlite3
import threading
import time
import warnings
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from stackemic.core.errors import ServingLoopWriteRefused, ServingLoopWriteWarning
from stackemic.databases import SQLite, sqlite_locks
from stackemic.databases.pool import mark_serving_loop
from stackemic.databases.sqlite_locks import (
    SERVING_LOOP_BUSY_TIMEOUT_MS,
    database_owner,
    is_sqlite_busy_error,
)
from stackemic.runtime.serve.execution.lifecycle import handle_commit

LOGGER = "stackemic.databases.sqlite"
# Another connection holds the lock this long; a warned write on the loop outwaits it.
HOLDS_SECONDS = 0.5


def _runtime(tmp_path: Path, **options):
    adapter = SQLite(str(tmp_path / "locks.db"), **options)
    runtime = adapter.build()
    with runtime.engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE items (id INTEGER PRIMARY KEY, value TEXT)")
    return runtime


def _busy_timeout(connection) -> int:
    return int(connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one())


def _hold_write_lock(path: Path) -> sqlite3.Connection:
    holder = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")
    holder.execute("INSERT INTO items (value) VALUES ('held')")
    return holder


def _insert(runtime, value: str) -> None:
    with runtime.session_local() as session:
        session.execute(text("INSERT INTO items (value) VALUES (:value)"), {"value": value})
        session.commit()


def _rows(path: Path) -> list[str]:
    with closing(sqlite3.connect(str(path))) as reader:
        return [row[0] for row in reader.execute("SELECT value FROM items ORDER BY id")]


def _tables(path: Path) -> list[str]:
    with closing(sqlite3.connect(str(path))) as reader:
        return [row[0] for row in reader.execute("SELECT name FROM sqlite_master ORDER BY name")]


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO items (value) VALUES ('loop')",
        "UPDATE items SET value = 'loop'",
        "DELETE FROM items",
        "CREATE TABLE other (id INTEGER PRIMARY KEY)",
    ],
)
async def test_refuse_mode_refuses_a_write_that_would_take_the_lock_without_contention(
    tmp_path: Path, statement: str
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5, serving_loop_writes="refuse")
    _insert(runtime, "seed")
    mark_serving_loop()
    with database_owner("Items.create request r-9"):
        with runtime.session_local() as session:
            with pytest.raises(ServingLoopWriteRefused) as refused:
                session.execute(text(statement))
            assert not session.connection().connection.driver_connection.in_transaction
    message = str(refused.value)
    assert refused.value.code == "serving_loop_write_refused"
    assert refused.value.status == 500
    assert "Items.create request r-9" in message
    assert statement.split()[0] in message
    assert "await Session.aflush()" in message
    assert "await Session.acommit()" in message
    assert "await self.jobs.aenqueue(" in message
    assert "(def)" in message
    assert "serving_loop_writes='refuse'" in message
    assert _rows(tmp_path / "locks.db") == ["seed"]
    assert _tables(tmp_path / "locks.db") == ["items"]
    runtime.engine.dispose()


async def test_a_refused_write_does_not_wait_for_the_lock_holder(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5, serving_loop_writes="refuse")
    caplog.set_level(logging.WARNING, logger=LOGGER)
    with closing(_hold_write_lock(tmp_path / "locks.db")) as holder:
        mark_serving_loop()
        started = time.monotonic()
        with pytest.raises(ServingLoopWriteRefused):
            _insert(runtime, "loop")
        waited = time.monotonic() - started
        holder.rollback()
    assert waited < SERVING_LOOP_BUSY_TIMEOUT_MS / 1000
    assert not [r for r in caplog.records if "database is locked" in r.getMessage()]
    runtime.engine.dispose()


@pytest.mark.parametrize(
    ("statement", "rows", "tables"),
    [
        ("INSERT INTO items (value) VALUES ('loop')", ["seed", "loop"], ["items"]),
        ("UPDATE items SET value = 'loop'", ["loop"], ["items"]),
        ("DELETE FROM items", [], ["items"]),
        ("CREATE TABLE other (id INTEGER PRIMARY KEY)", ["seed"], ["items", "other"]),
    ],
)
async def test_a_write_that_would_take_the_lock_on_a_serving_loop_warns_at_the_caller_and_runs(
    tmp_path: Path, statement: str, rows: list[str], tables: list[str]
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5)
    _insert(runtime, "seed")
    mark_serving_loop()
    with runtime.session_local() as session:
        with pytest.warns(ServingLoopWriteWarning) as caught:
            session.execute(text(statement))
        session.commit()
    [warning] = [w for w in caught if issubclass(w.category, ServingLoopWriteWarning)]
    assert Path(warning.filename) == Path(__file__)
    message = str(warning.message)
    assert statement.split()[0] in message
    assert "busy_timeout_seconds" in message
    assert "await Session.aflush()" in message
    assert "await Session.acommit()" in message
    assert "await self.jobs.aenqueue(" in message
    assert _rows(tmp_path / "locks.db") == rows
    assert _tables(tmp_path / "locks.db") == tables
    runtime.engine.dispose()


async def test_a_warned_write_on_a_serving_loop_waits_for_the_lock_holder_and_succeeds(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5)
    holder = _hold_write_lock(tmp_path / "locks.db")
    releaser = threading.Timer(HOLDS_SECONDS, holder.rollback)
    try:
        mark_serving_loop()
        releaser.start()
        started = time.monotonic()
        with pytest.warns(ServingLoopWriteWarning):
            _insert(runtime, "loop")
        waited = time.monotonic() - started
        releaser.join()
    finally:
        releaser.cancel()
        holder.close()
    assert waited >= HOLDS_SECONDS - 0.05
    assert _rows(tmp_path / "locks.db") == ["loop"]
    runtime.engine.dispose()


async def test_the_commit_of_a_warned_write_waits_for_the_readers(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5, pool_size=1, max_overflow=0)
    reader = sqlite3.connect(
        str(tmp_path / "locks.db"), isolation_level=None, check_same_thread=False
    )
    # In the rollback journal mode, a commit waits until no reader holds the database.
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM items").fetchone()
    releaser = threading.Timer(HOLDS_SECONDS, reader.rollback)
    try:
        mark_serving_loop()
        releaser.start()
        started = time.monotonic()
        with pytest.warns(ServingLoopWriteWarning):
            _insert(runtime, "loop")
        waited = time.monotonic() - started
        releaser.join()
    finally:
        releaser.cancel()
        reader.close()
    assert waited >= HOLDS_SECONDS - 0.05
    assert _rows(tmp_path / "locks.db") == ["loop"]
    # The next transaction of the loop waits only briefly again.
    with runtime.engine.connect() as connection:
        assert _busy_timeout(connection) == SERVING_LOOP_BUSY_TIMEOUT_MS
    runtime.engine.dispose()


async def test_a_serving_loop_write_warns_once_per_call_site(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5)
    mark_serving_loop()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("default")
        for value in ("first", "second"):
            _insert(runtime, value)
        with runtime.session_local() as session:
            session.execute(text("INSERT INTO items (value) VALUES (:value)"), {"value": "third"})
            session.commit()
    loop_writes = [w for w in caught if issubclass(w.category, ServingLoopWriteWarning)]
    assert len(loop_writes) == 2
    assert loop_writes[0].lineno != loop_writes[1].lineno
    assert _rows(tmp_path / "locks.db") == ["first", "second", "third"]
    runtime.engine.dispose()


async def test_a_write_in_a_worker_thread_of_a_serving_loop_does_not_warn(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5)
    mark_serving_loop()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        await asyncio.to_thread(_insert, runtime, "thread")
    assert not [w for w in caught if issubclass(w.category, ServingLoopWriteWarning)]
    assert _rows(tmp_path / "locks.db") == ["thread"]
    runtime.engine.dispose()


@pytest.mark.parametrize(("value", "error"), [("ignore", ValueError), (True, TypeError)])
def test_serving_loop_writes_accepts_only_warn_or_refuse(
    tmp_path: Path, value: object, error: type[Exception]
) -> None:
    with pytest.raises(error, match="serving_loop_writes must be 'warn' or 'refuse'"):
        SQLite(str(tmp_path / "locks.db"), serving_loop_writes=value)


async def test_writes_inside_a_transaction_that_holds_the_lock_run_on_a_serving_loop(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5)
    mark_serving_loop()
    # A durable-job boundary takes the lock with an explicit BEGIN IMMEDIATE on the loop.
    with runtime.session_local() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        session.execute(text("INSERT INTO items (value) VALUES ('boundary')"))
        session.commit()
    # A first write in a worker thread takes the lock for the rest of the transaction.
    session = runtime.session_local()
    try:
        await asyncio.to_thread(
            session.execute, text("INSERT INTO items (value) VALUES ('worker')")
        )
        session.execute(text("INSERT INTO items (value) VALUES ('loop')"))
        await asyncio.to_thread(session.commit)
    finally:
        session.close()
    assert _rows(tmp_path / "locks.db") == ["boundary", "worker", "loop"]
    runtime.engine.dispose()


async def test_an_explicit_begin_immediate_on_a_serving_loop_waits_only_briefly(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5)
    with closing(_hold_write_lock(tmp_path / "locks.db")) as holder:
        mark_serving_loop()
        started = time.monotonic()
        with runtime.engine.connect() as connection:
            with pytest.raises(OperationalError) as locked:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
        waited = time.monotonic() - started
        holder.rollback()
    assert is_sqlite_busy_error(locked.value)
    assert waited < 1.0
    runtime.engine.dispose()


async def test_a_read_on_a_serving_loop_waits_only_briefly_for_the_lock(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5)
    holder = sqlite3.connect(str(tmp_path / "locks.db"), isolation_level=None)
    try:
        # In the rollback journal mode, an exclusive lock stops the readers.
        holder.execute("BEGIN EXCLUSIVE")
        mark_serving_loop()
        started = time.monotonic()
        with runtime.engine.connect() as connection:
            with pytest.raises(OperationalError) as locked:
                connection.exec_driver_sql("SELECT count(*) FROM items").scalar_one()
        waited = time.monotonic() - started
    finally:
        holder.rollback()
        holder.close()
    assert is_sqlite_busy_error(locked.value)
    assert waited < 1.0
    runtime.engine.dispose()


async def test_a_worker_thread_of_a_serving_loop_waits_the_configured_busy_timeout(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=0.6, pool_size=1, max_overflow=0)
    mark_serving_loop()
    # The only pooled connection serves the loop first, so the thread reuses a capped one.
    with runtime.engine.connect() as connection:
        assert _busy_timeout(connection) == SERVING_LOOP_BUSY_TIMEOUT_MS
    with closing(_hold_write_lock(tmp_path / "locks.db")) as holder:
        started = time.monotonic()
        with pytest.raises(OperationalError):
            await asyncio.to_thread(_insert, runtime, "thread")
        waited = time.monotonic() - started
        holder.rollback()
    assert waited >= 0.5
    runtime.engine.dispose()


async def test_a_connection_returns_to_the_pool_with_the_configured_busy_timeout(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=2, pool_size=1, max_overflow=0)
    mark_serving_loop()
    with runtime.engine.connect() as connection:
        connection.exec_driver_sql("SELECT 1")

    def read_raw_busy_timeout() -> int:
        connection = runtime.engine.raw_connection()
        try:
            return int(connection.driver_connection.execute("PRAGMA busy_timeout").fetchone()[0])
        finally:
            connection.close()

    assert await asyncio.to_thread(read_raw_busy_timeout) == 2000
    runtime.engine.dispose()


def test_a_busy_timeout_set_on_a_thread_stays_for_its_statements(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=2)
    with runtime.engine.connect() as connection:
        connection.connection.driver_connection.execute("PRAGMA busy_timeout=1234")
        connection.exec_driver_sql("SELECT count(*) FROM items")
        assert _busy_timeout(connection) == 1234
        connection.connection.driver_connection.execute("PRAGMA busy_timeout=2000")
    runtime.engine.dispose()


async def test_a_commit_on_a_serving_loop_waits_only_briefly_for_readers(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=5)
    reader = sqlite3.connect(str(tmp_path / "locks.db"), isolation_level=None)
    try:
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM items").fetchone()
        mark_serving_loop()
        session = runtime.session_local()
        try:
            session.execute(text("BEGIN IMMEDIATE"))
            session.execute(text("INSERT INTO items (value) VALUES ('loop')"))
            started = time.monotonic()
            with pytest.raises(OperationalError) as locked:
                session.commit()
            waited = time.monotonic() - started
        finally:
            session.rollback()
            session.close()
    finally:
        reader.rollback()
        reader.close()
    assert is_sqlite_busy_error(locked.value)
    assert waited < 1.0
    runtime.engine.dispose()


async def test_the_request_commit_of_a_serving_loop_runs_in_a_worker_thread() -> None:
    loop_thread = threading.get_ident()
    committed_on: list[int] = []

    class Database:
        def commit(self) -> None:
            committed_on.append(threading.get_ident())

    mark_serving_loop()
    await handle_commit(Database())
    assert committed_on and committed_on[0] != loop_thread


async def test_the_request_commit_keeps_the_thread_off_a_serving_loop() -> None:
    caller = threading.get_ident()
    committed_on: list[int] = []

    class Database:
        def commit(self) -> None:
            committed_on.append(threading.get_ident())

    await handle_commit(Database())
    assert committed_on == [caller]


async def test_the_request_commit_awaits_an_async_session_on_a_serving_loop() -> None:
    committed: list[str] = []

    class Database:
        async def commit(self) -> None:
            committed.append("awaited")

    mark_serving_loop()
    await handle_commit(Database())
    assert committed == ["awaited"]


def test_a_busy_error_log_names_the_open_write_transaction(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=0.1, pool_size=2, max_overflow=0)
    holding = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with database_owner("Jobs.sweep request r-1"):
            with runtime.engine.connect() as connection:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                connection.exec_driver_sql("UPDATE items SET value = 'x' WHERE id = 1")
                holding.set()
                release.wait(5)
                connection.rollback()

    worker = threading.Thread(target=hold, name="holder-thread")
    worker.start()
    try:
        assert holding.wait(5)
        caplog.set_level(logging.WARNING, logger=LOGGER)
        with database_owner("Items.create request r-2"):
            with pytest.raises(OperationalError):
                _insert(runtime, "waiter")
    finally:
        release.set()
        worker.join(5)
    records = [r.getMessage() for r in caplog.records if "database is locked" in r.getMessage()]
    assert len(records) == 1
    message = records[0]
    assert "Items.create request r-2" in message
    assert "INSERT INTO items" in message
    assert "Jobs.sweep request r-1" in message
    assert "write" in message
    assert "holder-thread" in message
    assert "BEGIN IMMEDIATE" in message
    assert "UPDATE items SET value" in message
    runtime.engine.dispose()


def test_a_busy_error_log_shows_the_stack_of_a_long_write_transaction_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("stackemic.databases.sqlite_locks.LONG_HOLD_STACK_SECONDS", 0.2)
    runtime = _runtime(tmp_path, busy_timeout_seconds=0.1, pool_size=2, max_overflow=0)
    holding = threading.Event()
    release = threading.Event()

    def _stalled_between_statements() -> None:
        release.wait(5)

    def hold() -> None:
        with database_owner("durable job store"):
            with runtime.engine.connect() as connection:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                holding.set()
                _stalled_between_statements()
                connection.rollback()

    worker = threading.Thread(target=hold, name="holder-thread")
    worker.start()
    try:
        assert holding.wait(5)
        time.sleep(0.3)
        caplog.set_level(logging.WARNING, logger=LOGGER)
        for _ in range(2):
            with pytest.raises(OperationalError):
                _insert(runtime, "waiter")
    finally:
        release.set()
        worker.join(5)
    stacks = [r.getMessage() for r in caplog.records if "Its thread runs" in r.getMessage()]
    assert len(stacks) == 1
    assert "durable job store" in stacks[0]
    assert "holder-thread" in stacks[0]
    assert "_stalled_between_statements" in stacks[0]
    runtime.engine.dispose()


def test_a_busy_error_log_shows_no_stack_for_a_short_write_transaction(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=0.1, pool_size=2, max_overflow=0)
    holding = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with runtime.engine.connect() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            holding.set()
            release.wait(5)
            connection.rollback()

    worker = threading.Thread(target=hold, name="holder-thread")
    worker.start()
    try:
        assert holding.wait(5)
        caplog.set_level(logging.WARNING, logger=LOGGER)
        with pytest.raises(OperationalError):
            _insert(runtime, "waiter")
    finally:
        release.set()
        worker.join(5)
    assert any("database is locked" in r.getMessage() for r in caplog.records)
    assert not any("Its thread runs" in r.getMessage() for r in caplog.records)
    runtime.engine.dispose()


def test_a_busy_error_log_says_when_no_transaction_of_the_process_holds_the_lock(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=0.1)
    # A finished transaction of the process is no holder any more.
    _insert(runtime, "earlier")
    caplog.set_level(logging.WARNING, logger=LOGGER)
    with closing(_hold_write_lock(tmp_path / "locks.db")) as holder:
        with pytest.raises(OperationalError):
            _insert(runtime, "waiter")
        holder.rollback()
    messages = [r.getMessage() for r in caplog.records if "database is locked" in r.getMessage()]
    assert len(messages) == 1
    assert "no open transaction in this process" in messages[0]
    assert "earlier" not in messages[0]
    runtime.engine.dispose()


def test_a_statement_list_keeps_no_parameter_values(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    runtime = _runtime(tmp_path, busy_timeout_seconds=0.1, pool_size=2, max_overflow=0)
    with runtime.engine.connect() as holder:
        holder.execute(text("INSERT INTO items (value) VALUES (:value)"), {"value": "secret-value"})
        caplog.set_level(logging.WARNING, logger=LOGGER)
        with pytest.raises(OperationalError):
            _insert(runtime, "waiter")
        holder.rollback()
    message = next(r.getMessage() for r in caplog.records if "database is locked" in r.getMessage())
    assert "INSERT INTO items (value) VALUES (?)" in message
    assert "secret-value" not in message
    runtime.engine.dispose()


def test_a_connection_that_the_garbage_collector_returns_does_not_lock_the_monitor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _runtime(tmp_path)

    class Cycle:
        def __init__(self, connection) -> None:
            self.me, self.connection = self, connection

    is_write = sqlite_locks._is_write

    def collect_while_the_monitor_holds_its_lock(statement: str) -> bool:
        gc.collect()
        return is_write(statement)

    def work() -> None:
        forgotten = Cycle(runtime.engine.connect())
        forgotten.connection.exec_driver_sql("SELECT 1")
        del forgotten
        monkeypatch.setattr(sqlite_locks, "_is_write", collect_while_the_monitor_holds_its_lock)
        with runtime.engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")

    gc.collect()
    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(10)
    assert not thread.is_alive()
