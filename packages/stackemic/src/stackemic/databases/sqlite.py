"""SQLite database adapter for Stackemic runtime and schema operations."""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, Dict, Literal, Optional, cast
from urllib.parse import unquote

from sqlalchemy import URL, create_engine, event, text
from sqlalchemy.engine import Dialect, make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from .pool import ServingLoopQueuePool
from .sdk import (
    ConstraintCapabilities,
    DatabaseBuildResult,
    DatabaseCapabilities,
    DatabaseContext,
    DatabaseError,
    DatabaseReadiness,
    IndexCapabilities,
)
from .sqlite_locks import (
    SERVING_LOOP_WRITES,
    ServingLoopWrites,
    SQLiteLockMonitor,
    is_sqlite_busy_error,
)
from .sqlite_schema import SQLiteSchemaAdapter

SQLiteJournalMode = Literal["delete", "wal"]
_JOURNAL_MODES: tuple[SQLiteJournalMode, ...] = ("delete", "wal")
_SQLiteConnectTarget = tuple[str, Dict[str, Any]]
_DRIVER_BUSY_TIMEOUT_SECONDS = 5.0


class SQLiteJournalModeError(RuntimeError):
    """SQLite did not enter the journal mode configured on the adapter."""


SQLITE_CAPABILITIES = DatabaseCapabilities(
    backend="sqlite",
    constraints=ConstraintCapabilities(
        primary_key=True,
        not_null=True,
        unique=True,
        check=True,
        foreign_key=True,
        named=True,
        composite=True,
    ),
    indexes=IndexCapabilities(
        unique=True,
        composite=True,
        partial=True,
        expression=True,
    ),
    alter_constraint=False,
    constraint_changes_require_table_rebuild=True,
    transactional_ddl=False,
)


class SQLite:
    """SQLite database adapter.

    A runtime with several writers, such as durable jobs, the node network, and HTTP
    endpoints, should use a local file with ``journal_mode="wal"`` and an explicit
    ``busy_timeout_seconds``: readers then never wait for a writer. The default stays
    ``"delete"``, because WAL fails on network file systems and some container bind mounts.

    ``busy_timeout_seconds`` bounds the lock wait in worker threads and threads without an
    event loop (the driver default is 5 s). On a serving event loop a read or commit waits at
    most ``SERVING_LOOP_BUSY_TIMEOUT_MS`` (see ``stackemic.databases.sqlite_locks``).

    ``serving_loop_writes`` chooses what a synchronous write on a serving event loop does, such
    as ``Session.flush()`` in an ``async def`` endpoint. ``"warn"``, the default, emits a
    ``ServingLoopWriteWarning`` at the calling line and runs the write with the full busy timeout,
    while the loop serves nothing else. ``"refuse"`` raises ``ServingLoopWriteRefused`` before
    the write runs, also without contention: use it in tests to find these writes.
    """

    name = "sqlite"

    def __init__(
        self,
        db_path: Optional[str] = None,
        *,
        db_url: Optional[str] = None,
        journal_mode: SQLiteJournalMode = "delete",
        busy_timeout_seconds: float | None = None,
        serving_loop_writes: ServingLoopWrites = "warn",
        pool_size: int | None = None,
        max_overflow: int | None = None,
        pool_timeout_seconds: float | None = None,
        engine_options: Optional[Dict[str, Any]] = None,
        session_options: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.db_path = db_path
        self.db_url = db_url
        self.engine_options = dict(engine_options or {})
        self.journal_mode = _validate_journal_mode(journal_mode)
        self.serving_loop_writes = _validate_serving_loop_writes(serving_loop_writes)
        self.busy_timeout_seconds = _validate_positive_seconds(
            "busy_timeout_seconds", busy_timeout_seconds
        )
        self.pool_size = _validate_integer("pool_size", pool_size, minimum=1)
        self.max_overflow = _validate_integer("max_overflow", max_overflow, minimum=0)
        self.pool_timeout_seconds = _validate_positive_seconds(
            "pool_timeout_seconds", pool_timeout_seconds
        )
        _validate_typed_option_conflicts(
            busy_timeout_seconds=self.busy_timeout_seconds,
            pool_size=self.pool_size,
            max_overflow=self.max_overflow,
            pool_timeout_seconds=self.pool_timeout_seconds,
            engine_options=self.engine_options,
        )
        if _has_typed_pool_options(
            pool_size=self.pool_size,
            max_overflow=self.max_overflow,
            pool_timeout_seconds=self.pool_timeout_seconds,
        ) and is_sqlite_memory_url(
            _resolve_sqlite_url(db_path=db_path, db_url=db_url, project_root=None)
        ):
            raise ValueError("typed pool options require file-backed SQLite")
        if self.journal_mode == "wal" and is_sqlite_memory_url(
            _resolve_sqlite_url(db_path=db_path, db_url=db_url, project_root=None)
        ):
            raise ValueError("journal_mode='wal' requires file-backed SQLite")
        self.session_options = {"expire_on_commit": False, **dict(session_options or {})}
        self._runtime: DatabaseBuildResult | None = None
        self._contextless_target: _SQLiteConnectTarget | None = None

    def build(self, ctx: DatabaseContext | None = None) -> DatabaseBuildResult:
        if self._runtime is not None:
            if ctx is not None:
                if self._runtime.context is None:
                    expected_target = _sqlite_connect_target(
                        self._runtime.engine.dialect,
                        _resolve_sqlite_url(
                            db_path=self.db_path,
                            db_url=self.db_url,
                            project_root=ctx.project_root,
                        ),
                    )
                    if not is_sqlite_memory_url(self._runtime.db_url) and not _same_sqlite_file(
                        self._contextless_target, expected_target
                    ):
                        raise RuntimeError(
                            "A contextless file-backed SQLite runtime cannot be "
                            "attached when its target differs from the "
                            "project-root-anchored target."
                        )
                    self._runtime = replace(self._runtime, context=ctx)
                elif self._runtime.context != ctx:
                    raise RuntimeError(
                        "A SQLite adapter instance cannot be shared across different Stackemic runtimes."
                    )
            return self._runtime

        resolved_url = _resolve_sqlite_url(
            db_path=self.db_path,
            db_url=self.db_url,
            project_root=ctx.project_root if ctx is not None else None,
        )
        engine_kwargs: Dict[str, Any] = dict(self.engine_options)
        connect_args = dict(engine_kwargs.get("connect_args") or {})
        connect_args.setdefault("check_same_thread", False)
        if self.busy_timeout_seconds is not None:
            connect_args["timeout"] = self.busy_timeout_seconds
        engine_kwargs["connect_args"] = connect_args
        engine_kwargs["hide_parameters"] = True
        if is_sqlite_memory_url(resolved_url):
            engine_kwargs.setdefault("poolclass", StaticPool)
            # Every thread uses the one connection. A cached statement would be shared too, and
            # two threads that run it at the same time get wrong rows or end the process.
            connect_args.setdefault("cached_statements", 0)
        else:
            if self.pool_size is not None:
                engine_kwargs["pool_size"] = self.pool_size
            if self.max_overflow is not None:
                engine_kwargs["max_overflow"] = self.max_overflow
            if self.pool_timeout_seconds is not None:
                engine_kwargs["pool_timeout"] = self.pool_timeout_seconds
            if "pool" not in engine_kwargs and "poolclass" not in engine_kwargs:
                # The SQLAlchemy queue pool, with checkouts that never make a serving event loop
                # wait.
                engine_kwargs["poolclass"] = ServingLoopQueuePool

        engine = create_engine(_engine_url(resolved_url), **engine_kwargs)
        if ctx is None:
            self._contextless_target = _sqlite_connect_target(engine.dialect, resolved_url)
        busy_timeout_ms = (
            max(1, round(self.busy_timeout_seconds * 1000))
            if self.busy_timeout_seconds is not None
            else None
        )
        event.listen(
            engine,
            "connect",
            partial(
                _configure_sqlite_connection,
                busy_timeout_ms=busy_timeout_ms,
                journal_mode=None if is_sqlite_memory_url(resolved_url) else self.journal_mode,
            ),
        )
        SQLiteLockMonitor(
            busy_timeout_ms=busy_timeout_ms
            if busy_timeout_ms is not None
            else max(
                1, round(float(connect_args.get("timeout", _DRIVER_BUSY_TIMEOUT_SECONDS)) * 1000)
            ),
            serving_loop_writes=self.serving_loop_writes,
        ).install(engine)
        session_local = sessionmaker(bind=engine, **self.session_options)

        def session_factory() -> Iterator[Any]:
            database_session = session_local()
            try:
                yield database_session
            finally:
                database_session.close()

        schema = SQLiteSchemaAdapter(engine, SQLITE_CAPABILITIES)
        self._runtime = DatabaseBuildResult(
            session_factory=session_factory,
            db_url=resolved_url,
            engine=engine,
            session_local=session_local,
            backend_name=self.name,
            capabilities=SQLITE_CAPABILITIES,
            schema=schema,
            context=ctx,
        )
        return self._runtime

    @property
    def lock_wait_seconds(self) -> float:
        """The longest wait of a statement for a SQLite lock in a worker thread.

        An in-memory database has one connection, so no other writer holds its lock.
        """
        if is_sqlite_memory_url(
            _resolve_sqlite_url(db_path=self.db_path, db_url=self.db_url, project_root=None)
        ):
            return 0.0
        if self.busy_timeout_seconds is not None:
            return self.busy_timeout_seconds
        connect_args = self.engine_options.get("connect_args") or {}
        return float(connect_args.get("timeout", _DRIVER_BUSY_TIMEOUT_SECONDS))

    def resolve_capabilities(self) -> DatabaseCapabilities:
        return SQLITE_CAPABILITIES

    def close(self) -> None:
        runtime = self._runtime
        if runtime is not None:
            runtime.engine.dispose()

    def check_readiness(self) -> DatabaseReadiness:
        try:
            runtime = self.build()
            with runtime.engine.connect() as connection:
                connection.execute(text("SELECT 1")).scalar_one()
                foreign_keys = int(connection.execute(text("PRAGMA foreign_keys")).scalar_one())
                journal = str(connection.execute(text("PRAGMA journal_mode")).scalar_one()).lower()
            if foreign_keys != 1:
                return DatabaseReadiness(False, "SQLite foreign-key enforcement is disabled.")
            expected = "memory" if is_sqlite_memory_url(runtime.db_url) else self.journal_mode
            if journal != expected:
                return DatabaseReadiness(
                    False, f"SQLite journal_mode is '{journal}', expected '{expected}'."
                )
            return DatabaseReadiness(
                True,
                "SQLite is ready with foreign-key enforcement enabled "
                f"and journal_mode={expected}.",
            )
        except Exception as exc:
            return DatabaseReadiness(False, str(exc))

    def classify_error(self, error: Exception) -> DatabaseError | None:
        candidate: BaseException = error
        if is_sqlite_busy_error(error):
            return DatabaseError("database_busy", "Database is busy")
        if isinstance(error, PoolTimeoutError):
            return DatabaseError("database_pool_exhausted", "No database connection is free")
        if isinstance(error, DBAPIError) and error.orig is not None:
            candidate = error.orig
        message = str(candidate)
        normalized = message.lower()
        if "unique constraint failed" in normalized:
            return DatabaseError("unique_violation", message)
        if "check constraint failed" in normalized:
            constraint = message.rsplit(":", 1)[-1].strip() or None
            return DatabaseError("check_violation", message, constraint=constraint)
        if "foreign key constraint failed" in normalized:
            return DatabaseError("foreign_key_violation", message)
        if "not null constraint failed" in normalized:
            return DatabaseError("not_null_violation", message)
        return None


def _configure_sqlite_connection(
    dbapi_connection: Any,
    _connection_record: Any,
    *,
    busy_timeout_ms: int | None,
    journal_mode: SQLiteJournalMode | None,
) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        if busy_timeout_ms is not None:
            cursor.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
        if journal_mode is not None:
            row = cursor.execute(f"PRAGMA journal_mode={journal_mode.upper()}").fetchone()
            actual = str(row[0]).lower() if row is not None else ""
            if actual != journal_mode:
                raise SQLiteJournalModeError(
                    f"SQLite journal_mode is '{actual}', expected '{journal_mode}'."
                )
    finally:
        cursor.close()


def _validate_positive_seconds(name: str, value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a finite number > 0")
    normalized = float(value)
    if not math.isfinite(normalized) or normalized <= 0:
        raise ValueError(f"{name} must be a finite number > 0")
    return normalized


def _validate_journal_mode(value: Any) -> SQLiteJournalMode:
    if not isinstance(value, str):
        raise TypeError("journal_mode must be 'delete' or 'wal'")
    if value not in _JOURNAL_MODES:
        raise ValueError("journal_mode must be 'delete' or 'wal'")
    return cast(SQLiteJournalMode, value)


def _validate_serving_loop_writes(value: Any) -> ServingLoopWrites:
    if not isinstance(value, str):
        raise TypeError("serving_loop_writes must be 'warn' or 'refuse'")
    if value not in SERVING_LOOP_WRITES:
        raise ValueError("serving_loop_writes must be 'warn' or 'refuse'")
    return cast(ServingLoopWrites, value)


def _validate_integer(name: str, value: Any, *, minimum: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer >= {minimum}")
    if value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return cast(int, value)


def _has_typed_pool_options(
    *,
    pool_size: int | None,
    max_overflow: int | None,
    pool_timeout_seconds: float | None,
) -> bool:
    return any(value is not None for value in (pool_size, max_overflow, pool_timeout_seconds))


def _validate_typed_option_conflicts(
    *,
    busy_timeout_seconds: float | None,
    pool_size: int | None,
    max_overflow: int | None,
    pool_timeout_seconds: float | None,
    engine_options: Dict[str, Any],
) -> None:
    connect_args = engine_options.get("connect_args")
    if (
        busy_timeout_seconds is not None
        and isinstance(connect_args, Mapping)
        and "timeout" in connect_args
    ):
        raise ValueError("busy_timeout_seconds conflicts with engine_options.connect_args.timeout")
    conflicts = (
        (pool_size, "pool_size", "pool_size"),
        (max_overflow, "max_overflow", "max_overflow"),
        (pool_timeout_seconds, "pool_timeout", "pool_timeout_seconds"),
    )
    for typed_value, engine_key, typed_name in conflicts:
        if typed_value is not None and engine_key in engine_options:
            raise ValueError(f"{typed_name} conflicts with engine_options.{engine_key}")
    if _has_typed_pool_options(
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_timeout_seconds=pool_timeout_seconds,
    ) and ({"pool", "poolclass"} & engine_options.keys()):
        raise ValueError("typed pool options conflict with engine_options pool or poolclass")


def _resolve_sqlite_url(
    *,
    db_path: Optional[str],
    db_url: Optional[str],
    project_root: Path | None,
) -> str:
    if db_url is not None and str(db_url).strip():
        resolved = str(db_url).strip()
        if make_url(resolved).get_backend_name() != "sqlite":
            raise ValueError("SQLite only supports sqlite URLs.")
        if project_root is None:
            return resolved
        database, query = split_sqlite_url(resolved)
        if database in (None, "", ":memory:"):
            return resolved
        uri_prefix = "file:" if database.startswith("file:") else ""
        database_path = database[len(uri_prefix) :]
        if database_path == ":memory:":
            return resolved
        # The path is anchored as written, so a symlink named by the URL text is followed.
        path = _resolve_database_path(database_path, project_root=project_root)
        return _raw_sqlite_url(f"{uri_prefix}{path}", query)

    if db_path is None or str(db_path).strip() == "":
        return "sqlite://"

    raw_path = str(db_path).strip()
    if raw_path == ":memory:":
        return "sqlite:///:memory:"

    path = _resolve_database_path(raw_path, project_root=project_root)
    return _raw_sqlite_url(str(path), "")


def split_sqlite_url(url: str) -> tuple[str | None, str]:
    """Return the database text of a SQLite URL exactly as written, and its raw query.

    SQLAlchemy 2.1 percent-decodes the database part of a URL. Stackemic keeps the text as
    written, which is what SQLAlchemy 2.0 handed to the driver: a plain path is opened under
    that literal name, and a `file:` URI is decoded once, by SQLite itself.
    """

    text_url = url.strip()
    _, separator, rest = text_url.partition("://")
    if not separator:
        raise ValueError("SQLite URL must name a database after 'sqlite:///'.")
    location, _, query = rest.partition("?")
    if location == "":
        return None, query
    if not location.startswith("/"):
        raise ValueError("SQLite URL must use the form 'sqlite:///<path>'.")
    return location[1:], query


def _raw_sqlite_url(database: str, query: str) -> str:
    """Return a SQLite URL whose database text is `database`, taken literally."""

    if "?" in database:
        # A query separator cannot be written inside the database text; refuse rather than
        # let the driver open a different file.
        raise ValueError("A SQLite database path must not contain '?'.")
    base = f"sqlite:///{database}"
    return f"{base}?{query}" if query else base


def _engine_url(url: str) -> URL:
    """Return the SQLAlchemy URL object whose database is the literal text of `url`."""

    database, _ = split_sqlite_url(url)
    return URL.create("sqlite", database=database, query=make_url(url).query)


def _resolve_database_path(value: str, *, project_root: Path | None) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute() and project_root is not None:
        path = project_root / path
    return path.resolve() if project_root is not None else path


def _sqlite_connect_target(dialect: Dialect, url: str) -> _SQLiteConnectTarget:
    # The dialect makes a plain path absolute when it is called, so the target of a
    # contextless build is the path its engine passes to the driver.
    arguments, options = dialect.create_connect_args(_engine_url(url))
    return str(arguments[0]), dict(options)


def _same_sqlite_file(
    recorded: _SQLiteConnectTarget | None, expected: _SQLiteConnectTarget
) -> bool:
    if recorded is None:
        return False
    return _canonical_sqlite_target(recorded) == _canonical_sqlite_target(expected)


def _canonical_sqlite_target(target: _SQLiteConnectTarget) -> _SQLiteConnectTarget:
    # SQLite opens a relative name against the working directory of each connection,
    # so only an absolute file is resolved. SQLite decodes escapes in a file: URI path.
    filename, options = target
    prefix, location, query = "", filename, ""
    if options.get("uri") and filename.startswith("file:"):
        location, separator, rest = filename[len("file:") :].partition("?")
        prefix, location, query = "file:", unquote(location), separator + rest
    path = Path(location)
    if path.is_absolute():
        filename = f"{prefix}{path.resolve()}{query}"
    return filename, options


def is_sqlite_memory_url(url: str) -> bool:
    parsed = make_url(url)
    return parsed.get_backend_name() == "sqlite" and parsed.database in (None, "", ":memory:")


__all__ = [
    "SQLite",
    "SQLITE_CAPABILITIES",
    "SQLiteJournalMode",
    "SQLiteJournalModeError",
    "is_sqlite_memory_url",
]
