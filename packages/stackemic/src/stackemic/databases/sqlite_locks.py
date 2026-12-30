"""SQLite lock waits on serving event loops, and the open transactions behind a busy error.

A synchronous SQLite statement that waits for a lock blocks the thread that runs it. On an event
loop that serves requests, the wait stops every request of that loop. On a serving event loop,
:class:`SQLiteLockMonitor` applies these rules:

- A write statement that would start the write transaction is a synchronous write on the loop,
  such as ``Session.flush()``, ``Session.commit()``, an autoflush, or ``jobs.enqueue()`` in async
  code. With ``serving_loop_writes="warn"``, the default, it emits a
  :class:`ServingLoopWriteWarning` at the first caller frame outside Stackemic and SQLAlchemy,
  and runs: its transaction waits up to the full busy timeout, for its statements and its
  commit, and the loop serves nothing else meanwhile. With ``serving_loop_writes="refuse"``, it
  raises :class:`ServingLoopWriteRefused` before it runs, also without contention. Async code
  writes without either with ``await Session.aflush()``, ``await Session.acommit()``,
  ``await jobs.aenqueue()``, or the request commit, which run in a worker thread.
- Any other statement or commit (a read, an explicit ``BEGIN IMMEDIATE``, a write inside a
  transaction that already holds the lock) waits at most :data:`SERVING_LOOP_BUSY_TIMEOUT_MS`.

In other threads the configured busy timeout applies.

:func:`interrupt_statements_on_stop` interrupts the SQLite statement that a session runs when its
execution is stopped, such as a synchronous handler detached at its request deadline. The
statement fails with ``interrupted``, the handler fails, and its transaction rolls back, so it
releases the write lock. SQLite cannot interrupt a lock wait or a transaction that runs no
statement: such a handler keeps its transaction until it returns.

SQLite reports ``database is locked`` without the connection that holds the lock. The monitor
records each open transaction of the engine: its owner, thread, start time, and statements
(without parameter values). On a busy error, it logs the waiter and these open transactions.
For a write transaction open :data:`LONG_HOLD_STACK_SECONDS` or longer, it also logs the current
stack of its thread once, so a thread that stopped while it holds the lock shows where it is.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
import threading
import time
import traceback
import warnings
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

import sqlalchemy
from sqlalchemy import event
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session as OrmSession

from stackemic.core.errors.types import ServingLoopWriteRefused, ServingLoopWriteWarning

from .pool import on_serving_loop

LONG_HOLD_STACK_SECONDS = 1.0
"""A write transaction open this long when a busy error names it: the log adds the stack of its thread."""

SERVING_LOOP_BUSY_TIMEOUT_MS = 100
"""Longest SQLite lock wait of a read or commit on a serving event loop, far below the 1 s stall warning."""

_SQLITE_BUSY = int(getattr(sqlite3, "SQLITE_BUSY", 5))
_SQLITE_LOCKED = int(getattr(sqlite3, "SQLITE_LOCKED", 6))
ServingLoopWrites = Literal["warn", "refuse"]
"""What a synchronous write on a serving event loop does: warn and wait, or fail at once."""

SERVING_LOOP_WRITES: tuple[ServingLoopWrites, ...] = ("warn", "refuse")

_LOOP_CAPPED = "stackemic_sqlite_loop_capped"
# A transaction that took the write lock on the loop in warn mode waits the full busy timeout.
_LOOP_WRITE = "stackemic_sqlite_loop_write"
# A warning names the first caller frame outside these packages and the code that SQLAlchemy
# generates: the code that asked to write.
_INTERNAL_PATHS = (
    *(
        os.path.dirname(os.path.abspath(path)) + os.sep
        for path in (os.path.dirname(os.path.abspath(__file__)), sqlalchemy.__file__)
    ),
    "<sqlalchemy ",
)
_STATEMENTS_KEPT = 8
_STATEMENT_CHARS = 200
_HOLDERS_LOGGED = 5
_READ_PREFIXES = ("SELECT", "PRAGMA", "EXPLAIN", "SAVEPOINT", "RELEASE", "ROLLBACK", "WITH")
_OWNER: ContextVar[str | None] = ContextVar("stackemic_database_owner", default=None)
logger = logging.getLogger("stackemic.databases.sqlite")


def is_sqlite_busy_error(error: BaseException) -> bool:
    """Return whether ``error`` is a SQLite busy or locked error."""

    candidate: BaseException = error
    if isinstance(error, DBAPIError) and error.orig is not None:
        candidate = error.orig
    if not isinstance(candidate, sqlite3.Error):
        return False
    code = getattr(candidate, "sqlite_errorcode", None)
    if not isinstance(code, int):
        return False
    return code & 0xFF in {_SQLITE_BUSY, _SQLITE_LOCKED}


@contextmanager
def database_owner(label: str, *, fallback: bool = False) -> Iterator[None]:
    """Name the owner of the transactions that start in this context.

    With ``fallback=True`` the label applies only when no owner is set yet.
    """

    if fallback and _OWNER.get() is not None:
        yield
        return
    token = _OWNER.set(label)
    try:
        yield
    finally:
        _OWNER.reset(token)


def _current_owner() -> str:
    return _OWNER.get() or "no named owner"


def _is_write(statement: str) -> bool:
    head = statement.lstrip()[:32].upper()
    if head.startswith("BEGIN"):
        return "IMMEDIATE" in head or "EXCLUSIVE" in head
    return not head.startswith(_READ_PREFIXES)


def _takes_write_lock(dbapi_connection: Any, statement: str) -> bool:
    """Whether ``statement`` would start the SQLite write transaction implicitly.

    An explicit ``BEGIN`` and a statement inside a transaction that already holds the write
    lock do not take it again.
    """

    if statement.lstrip()[:5].upper() == "BEGIN" or not _is_write(statement):
        return False
    return not getattr(dbapi_connection, "in_transaction", False)


_REMEDY = (
    "In async code, write with await Session.aflush() or await Session.acommit(), enqueue "
    "with await self.jobs.aenqueue(...), let the request commit write the changes, or make "
    "the method synchronous (def). These wait up to busy_timeout_seconds in a worker thread."
)


def _statement_head(statement: str) -> str:
    return " ".join(statement.split())[:_STATEMENT_CHARS]


def _warning_message(statement: str) -> str:
    # No owner label: it can name a request, and the warning text must stay the same for one
    # call site, so that the warnings filter shows it once.
    return (
        f"Synchronous SQLite write on the server event loop: {_statement_head(statement)!r}. "
        "It waits for the SQLite write lock on the loop thread, up to busy_timeout_seconds, "
        f"and the loop serves no other request meanwhile. {_REMEDY}"
    )


def _refusal_message(statement: str) -> str:
    return (
        f"Synchronous SQLite write on the server event loop: {_current_owner()} ran "
        f"{_statement_head(statement)!r}. SQLite(serving_loop_writes='refuse') refuses it: the "
        "write would wait for the SQLite write lock on the loop thread and stop every request "
        f"of the loop. {_REMEDY}"
    )


def warn_at_caller(message: str, category: type[Warning]) -> None:
    """Emit ``category`` at the first frame outside Stackemic and SQLAlchemy.

    The warnings filters then apply to that call site: the default filter shows the warning
    once for each site, and ``-W error::stackemic.core.errors.ServingLoopWriteWarning`` makes it
    an error.
    """

    frame = sys._getframe(1)
    while frame.f_back is not None and frame.f_code.co_filename.startswith(_INTERNAL_PATHS):
        frame = frame.f_back
    module_globals = frame.f_globals
    warnings.warn_explicit(
        message,
        category,
        frame.f_code.co_filename,
        frame.f_lineno,
        module=module_globals.get("__name__", "<string>"),
        registry=module_globals.setdefault("__warningregistry__", {}),
        module_globals=module_globals,
    )


def interrupt_statements_on_stop(db: Any, cancellation: Any) -> Callable[[], None]:
    """Interrupt the running SQLite statements of ``db`` when ``cancellation`` stops.

    Only the connections that the session holds in its open transaction are interrupted:
    a connection is forgotten before the session commits or rolls back and returns it to
    the pool. Return the function that stops the watch.
    """

    if not isinstance(db, OrmSession):
        return lambda: None
    lock = threading.Lock()
    held: list[sqlite3.Connection] = []

    def after_begin(_session: Any, _transaction: Any, connection: Any) -> None:
        driver = getattr(connection.connection, "driver_connection", None)
        if isinstance(driver, sqlite3.Connection):
            with lock:
                held.append(driver)

    def forget(*_args: Any) -> None:
        with lock:
            held.clear()

    def forget_at_root_end(_session: Any, transaction: Any) -> None:
        if getattr(transaction, "parent", None) is None:
            forget()

    def interrupt(_reason: str) -> None:
        with lock:
            for driver in held:
                driver.interrupt()

    listeners = (
        ("after_begin", after_begin),
        ("after_commit", forget),
        ("after_rollback", forget),
        ("after_transaction_end", forget_at_root_end),
    )
    for name, listener in listeners:
        event.listen(db, name, listener)
    remove_callback = cancellation.on_cancel(interrupt)

    def stop() -> None:
        remove_callback()
        for name, listener in listeners:
            if event.contains(db, name, listener):
                event.remove(db, name, listener)
        forget()

    return stop


@dataclass
class _OpenTransaction:
    owner: str
    thread: str
    thread_id: int
    started_at: float
    started_monotonic: float
    statements: deque[str] = field(default_factory=lambda: deque(maxlen=_STATEMENTS_KEPT))
    writes: bool = False
    committing: bool = False
    stack_logged: bool = False

    def describe(self, now: float) -> str:
        mode = "write" if self.writes else "read"
        if self.committing:
            mode += ", committing"
        started = datetime.fromtimestamp(self.started_at, timezone.utc).isoformat(
            timespec="milliseconds"
        )
        statements = " | ".join(self.statements) or "no statement yet"
        return (
            f"{self.owner} ({mode}, thread {self.thread}, started {started}, "
            f"open {now - self.started_monotonic:.2f} s, statements: {statements})"
        )


class SQLiteLockMonitor:
    """Limit lock waits on serving event loops and name the holders of a busy lock."""

    def __init__(
        self, *, busy_timeout_ms: int, serving_loop_writes: ServingLoopWrites = "warn"
    ) -> None:
        self.busy_timeout_ms = busy_timeout_ms
        self.serving_loop_writes = serving_loop_writes
        self._loop_busy_timeout_ms = min(SERVING_LOOP_BUSY_TIMEOUT_MS, busy_timeout_ms)
        # The garbage collector can return a forgotten connection to the pool while this thread
        # holds the lock, and ``_checkin`` then takes it again.
        self._lock = threading.RLock()
        self._open: dict[int, _OpenTransaction] = {}

    def install(self, engine: Any) -> None:
        event.listen(engine, "begin", self._begin)
        event.listen(engine, "before_cursor_execute", self._before_cursor_execute)
        event.listen(engine, "commit", self._commit)
        event.listen(engine, "rollback", self._end)
        event.listen(engine, "handle_error", self._handle_error)
        event.listen(engine.pool, "checkin", self._checkin)

    def _begin(self, connection: Any) -> None:
        connection.connection.info.pop(_LOOP_WRITE, None)
        entry = _OpenTransaction(
            owner=_current_owner(),
            thread=threading.current_thread().name,
            thread_id=threading.get_ident(),
            started_at=time.time(),
            started_monotonic=time.monotonic(),
        )
        with self._lock:
            self._open[id(connection.connection.info)] = entry

    def _before_cursor_execute(
        self, connection: Any, _cursor: Any, statement: str, *_args: Any
    ) -> None:
        proxied = connection.connection
        if on_serving_loop() and _takes_write_lock(proxied.driver_connection, statement):
            if self.serving_loop_writes == "refuse":
                raise ServingLoopWriteRefused(_refusal_message(statement))
            warn_at_caller(_warning_message(statement), ServingLoopWriteWarning)
            proxied.info[_LOOP_WRITE] = True
        self._bound_lock_wait(proxied.driver_connection, proxied.info)
        with self._lock:
            entry = self._open.get(id(proxied.info))
            if entry is None:
                return
            entry.statements.append(" ".join(statement.split())[:_STATEMENT_CHARS])
            if _is_write(statement):
                entry.writes = True

    def _commit(self, connection: Any) -> None:
        proxied = connection.connection
        self._bound_lock_wait(proxied.driver_connection, proxied.info)
        with self._lock:
            entry = self._open.get(id(proxied.info))
            if entry is not None:
                entry.committing = True

    def _end(self, connection: Any) -> None:
        info = connection.connection.info
        info.pop(_LOOP_WRITE, None)
        with self._lock:
            self._open.pop(id(info), None)

    def _checkin(self, dbapi_connection: Any, connection_record: Any) -> None:
        info = connection_record.info
        info.pop(_LOOP_WRITE, None)
        with self._lock:
            self._open.pop(id(info), None)
        if dbapi_connection is not None and info.pop(_LOOP_CAPPED, False):
            _set_busy_timeout(dbapi_connection, self.busy_timeout_ms)

    def _bound_lock_wait(self, dbapi_connection: Any, info: dict[Any, Any]) -> None:
        capped = bool(info.get(_LOOP_CAPPED))
        if on_serving_loop() and not info.get(_LOOP_WRITE):
            if not capped:
                _set_busy_timeout(dbapi_connection, self._loop_busy_timeout_ms)
                info[_LOOP_CAPPED] = True
        elif capped:
            _set_busy_timeout(dbapi_connection, self.busy_timeout_ms)
            info.pop(_LOOP_CAPPED, None)

    def _handle_error(self, context: Any) -> None:
        if not is_sqlite_busy_error(context.original_exception):
            return
        connection = context.connection
        key = id(connection.connection.info) if connection is not None else None
        now = time.monotonic()
        with self._lock:
            waiter = self._open.get(key) if key is not None else None
            opened = self._open.copy()
        holders = [entry for entry_key, entry in opened.items() if entry_key != key]
        holders.sort(key=lambda entry: (not entry.writes, entry.started_monotonic))
        statement = " ".join((context.statement or "COMMIT").split())[:_STATEMENT_CHARS]
        if holders:
            listed = "; ".join(entry.describe(now) for entry in holders[:_HOLDERS_LOGGED])
            if len(holders) > _HOLDERS_LOGGED:
                listed += f"; and {len(holders) - _HOLDERS_LOGGED} more"
        else:
            listed = (
                "no open transaction in this process; another process or a connection "
                "outside this engine holds the lock"
            )
        logger.warning(
            "SQLite database is locked: %s on thread %s waited for %r. Open transactions: %s",
            waiter.owner if waiter is not None else _current_owner(),
            threading.current_thread().name,
            statement,
            listed,
        )
        self._log_long_hold_stacks(holders, now)

    def _log_long_hold_stacks(self, holders: list[_OpenTransaction], now: float) -> None:
        """Log where the thread of each long write transaction is, once per transaction.

        A transaction that holds the write lock while its thread runs no statement, such as a
        thread that waits for the GIL or for a page fault, shows its cause only in this stack.
        """

        frames = sys._current_frames()
        for entry in holders:
            open_seconds = now - entry.started_monotonic
            if not entry.writes or open_seconds < LONG_HOLD_STACK_SECONDS:
                continue
            frame = frames.get(entry.thread_id)
            with self._lock:
                if entry.stack_logged or frame is None:
                    continue
                entry.stack_logged = True
            logger.warning(
                "SQLite write transaction of %s is open %.2f s on thread %s. Its thread runs:\n%s",
                entry.owner,
                open_seconds,
                entry.thread,
                "".join(traceback.format_stack(frame)).rstrip(),
            )


def _set_busy_timeout(dbapi_connection: Any, milliseconds: int) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(f"PRAGMA busy_timeout={int(milliseconds)}")
    finally:
        cursor.close()


__all__ = [
    "SERVING_LOOP_BUSY_TIMEOUT_MS",
    "SERVING_LOOP_WRITES",
    "SQLiteLockMonitor",
    "ServingLoopWrites",
    "database_owner",
    "interrupt_statements_on_stop",
    "is_sqlite_busy_error",
    "warn_at_caller",
]
