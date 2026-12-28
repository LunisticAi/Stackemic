"""The SQLite file of the vector backend: connections, transactions and physical layout.

Every index owns two tables. ``v<id>_rows`` holds the fields of each row, and ``v<id>_vectors``
holds its float32 vector. A row is never changed in place: an update ends the old row and adds a
new one. ``_from`` is the version that added a row and ``_to`` the version that ended it, so a scan
reads one version while other writes continue. A row key (``pk``) is never used again, so a vector
that was read once stays valid for that key.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
import weakref
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from stackemic.vectors.backend import VectorError, VectorIndexNotFoundError

APPLICATION_ID = 0x53564543  # "SVEC"
SCHEMA_VERSION = 1
BUSY_TIMEOUT_SECONDS = 30.0
_PAGE_SIZE = 16_384
_MAX_IDLE_CONNECTIONS = 8

_SCHEMA = """
CREATE TABLE stackemic_vector_store (id TEXT NOT NULL);
CREATE TABLE stackemic_vector_indexes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    dimension INTEGER NOT NULL,
    metric TEXT NOT NULL,
    vector_column TEXT NOT NULL,
    upsert_key TEXT NOT NULL,
    config TEXT NOT NULL,
    fields TEXT NOT NULL,
    version INTEGER NOT NULL,
    oldest_version INTEGER NOT NULL,
    row_count INTEGER NOT NULL
);
CREATE TABLE stackemic_vector_versions (
    index_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    committed_at REAL NOT NULL,
    PRIMARY KEY (index_id, version)
) WITHOUT ROWID;
CREATE TABLE stackemic_vector_secondary (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    index_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    field TEXT NOT NULL,
    kind TEXT NOT NULL,
    UNIQUE (index_id, name)
);
"""

_OWN_NAMES = re.compile(r"stackemic_vector_|sqlite_|v\d+_")

# SQLite forbids the use, and the close, of a connection in a forked child. The child keeps the
# inherited connections here, unused.
_INHERITED: list[sqlite3.Connection] = []


@dataclass(frozen=True)
class SecondaryIndex:
    """A full-text index (``fts``) or a filter index (``btree``, ``bitmap``) of one field."""

    id: int
    name: str
    field: str
    kind: str


@dataclass(frozen=True)
class StoredIndex:
    """One vector index, as the open transaction sees it."""

    id: int
    name: str
    dimension: int
    metric: str
    vector_column: str
    upsert_key: str
    config: dict[str, str]
    fields: dict[str, str]
    version: int
    oldest_version: int
    row_count: int
    secondary: tuple[SecondaryIndex, ...] = field(default=())

    @property
    def rows(self) -> str:
        return f"v{self.id}_rows"

    @property
    def live(self) -> str:
        """An index of the live rows only, so that reading their keys reads no field."""

        return f"v{self.id}_live"

    @property
    def vectors(self) -> str:
        return f"v{self.id}_vectors"

    def physical(self, index: SecondaryIndex) -> str:
        return f"v{self.id}_x{index.id}"

    def column(self, name: str) -> str:
        """The physical column of a field. Physical names never contain text from a caller."""

        for position, known in enumerate(self.fields):
            if known == name:
                return f"c{position}"
        raise VectorError(f"Vector index '{self.name}' has no field '{name}'")

    @property
    def full_text(self) -> tuple[SecondaryIndex, ...]:
        return tuple(index for index in self.secondary if index.kind == "fts")


class Store:
    """Opens the file on first use, and gives each caller a transaction of its own."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._idle: list[sqlite3.Connection] = []
        self._pid = os.getpid()
        self._pool_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._ready = False
        self._identity = ""
        self._finalizer = weakref.finalize(self, _close_all, self._idle, self._pid)

    @property
    def identity(self) -> str:
        """The identity of the file. A new file at the same path has another one."""

        return self._identity

    def close(self) -> None:
        """Close the idle connections. The next call opens the file again."""

        with self._pool_lock:
            _close_all(self._idle, self._pid)

    @contextlib.contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """One consistent view of the file. It never waits for a writer."""

        with self._transaction("BEGIN") as connection:
            yield connection

    @contextlib.contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """One atomic write. Writers of every process run one at a time."""

        with self._write_lock, self._transaction("BEGIN IMMEDIATE") as connection:
            yield connection

    @contextlib.contextmanager
    def maintenance(self) -> Iterator[sqlite3.Connection]:
        """A connection without a transaction, for commands that cannot run inside one."""

        with self._write_lock, self._connection() as connection:
            yield connection

    @contextlib.contextmanager
    def _transaction(self, begin: str) -> Iterator[sqlite3.Connection]:
        with self._connection() as connection:
            connection.execute(begin)
            try:
                yield connection
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise

    @contextlib.contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        try:
            connection = self._acquire()
            try:
                yield connection
            except sqlite3.Error:
                connection.close()
                raise
            except BaseException:
                self._release(connection)
                raise
            self._release(connection)
        except sqlite3.Error as exc:
            raise VectorError(f"SQLite vector store '{self.path}' failed: {exc}") from exc

    def _acquire(self) -> sqlite3.Connection:
        with self._pool_lock:
            if self._pid != os.getpid():
                _INHERITED.extend(self._idle)
                self._idle.clear()
                self._pid = os.getpid()
                self._finalizer.detach()
                self._finalizer = weakref.finalize(self, _close_all, self._idle, self._pid)
            if self._idle:
                return self._idle.pop()
            connection = self._connect()
            try:
                if not self._ready:
                    _prepare(connection, self.path)
                    self._ready = True
                connection.execute("PRAGMA synchronous=NORMAL")
                row = connection.execute("SELECT id FROM stackemic_vector_store").fetchone()
                self._identity = str(row[0])
            except BaseException:
                connection.close()
                raise
            return connection

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return sqlite3.connect(
            self.path,
            timeout=BUSY_TIMEOUT_SECONDS,
            isolation_level=None,
            check_same_thread=False,
        )

    def _release(self, connection: sqlite3.Connection) -> None:
        with self._pool_lock:
            if self._pid == os.getpid() and len(self._idle) < _MAX_IDLE_CONNECTIONS:
                self._idle.append(connection)
                return
        connection.close()


def _close_all(connections: list[sqlite3.Connection], pid: int) -> None:
    if pid != os.getpid():
        _INHERITED.extend(connections)
        connections.clear()
        return
    while connections:
        connections.pop().close()


def _prepare(connection: sqlite3.Connection, path: Path) -> None:
    """Create the layout in an empty file. Refuse a file that holds something else."""

    if _is_store(connection, path):
        return
    connection.execute(f"PRAGMA page_size={_PAGE_SIZE}")
    connection.execute("PRAGMA auto_vacuum=INCREMENTAL")
    _enable_wal(connection)
    connection.execute("BEGIN IMMEDIATE")
    try:
        if not _is_store(connection, path):  # another process can create the layout first
            for statement in filter(str.strip, _SCHEMA.split(";")):
                connection.execute(statement)
            connection.execute("INSERT INTO stackemic_vector_store VALUES (?)", (uuid.uuid4().hex,))
            connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
            connection.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        connection.execute("COMMIT")
    except BaseException:
        connection.execute("ROLLBACK")
        raise


def _is_store(connection: sqlite3.Connection, path: Path) -> bool:
    # One transaction for the three reads: another process can create the layout between them.
    own_transaction = not connection.in_transaction
    try:
        if own_transaction:
            connection.execute("BEGIN")
        application = int(connection.execute("PRAGMA application_id").fetchone()[0])
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        names = [str(row[0]) for row in connection.execute("SELECT name FROM sqlite_master")]
    except sqlite3.DatabaseError as exc:
        if isinstance(exc, sqlite3.OperationalError):
            raise
        raise VectorError(f"'{path}' is not a SQLite vector store: {exc}") from exc
    finally:
        if own_transaction and connection.in_transaction:
            connection.execute("ROLLBACK")
    if application == APPLICATION_ID:
        if version != SCHEMA_VERSION:
            raise VectorError(
                f"SQLite vector store '{path}' has layout {version}; this version of "
                f"stackemic-sqlite-vectors reads layout {SCHEMA_VERSION}"
            )
        foreign = [name for name in names if not _OWN_NAMES.match(name)]
        if not foreign:
            return True
        names = foreign
    if names or application:
        raise VectorError(
            f"'{path}' is not a SQLite vector store: it holds {', '.join(sorted(names)[:3])}. "
            "Give SQLiteVectors a file of its own, never the application database"
        )
    return False


def _enable_wal(connection: sqlite3.Connection) -> None:
    # The change to WAL needs the file alone, and SQLite does not always wait for it.
    deadline = time.monotonic() + BUSY_TIMEOUT_SECONDS
    while True:
        try:
            mode = str(connection.execute("PRAGMA journal_mode=WAL").fetchone()[0])
        except sqlite3.OperationalError:
            if time.monotonic() > deadline:
                raise
        else:
            if mode.lower() == "wal":
                return
            raise VectorError(
                f"The SQLite vector store needs WAL, and the file system gives {mode}"
            )
        time.sleep(0.01)


def load_index(connection: sqlite3.Connection, name: str) -> StoredIndex:
    row = connection.execute(
        "SELECT id, name, dimension, metric, vector_column, upsert_key, config, fields, version,"
        " oldest_version, row_count FROM stackemic_vector_indexes WHERE name = ?",
        (name,),
    ).fetchone()
    if row is None:
        raise VectorIndexNotFoundError(name)
    secondary = connection.execute(
        "SELECT id, name, field, kind FROM stackemic_vector_secondary WHERE index_id = ?"
        " ORDER BY id",
        (row[0],),
    )
    return StoredIndex(
        id=row[0],
        name=row[1],
        dimension=row[2],
        metric=row[3],
        vector_column=row[4],
        upsert_key=row[5],
        config=json.loads(row[6]),
        fields=dict(json.loads(row[7])),
        version=row[8],
        oldest_version=row[9],
        row_count=row[10],
        secondary=tuple(SecondaryIndex(*item) for item in secondary),
    )


__all__ = ["SecondaryIndex", "Store", "StoredIndex", "load_index"]
