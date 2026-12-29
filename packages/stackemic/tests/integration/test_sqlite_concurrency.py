from __future__ import annotations

import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError, TimeoutError
from stackemic import POST, BaseModel, Session, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.plugins.auth import Auth, AuthConfig
from stackemic.plugins.auth.providers import JWTConfig, JWTProvider
from stackemic.tooling.testing.helpers import LifespanTestClient as TestClient

pytestmark = pytest.mark.integration


class BusyRecord(Stack(BaseModel)):
    __tablename__ = "busy_records"

    value: str

    @POST
    def create(self, value):
        record = BusyRecord(value=value)
        Session.add(record)
        Session.commit()
        return record


def _database(tmp_path, **options):
    adapter = SQLite(str(tmp_path / "concurrency.db"), **options)
    runtime = adapter.build()
    with runtime.engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE records (id INTEGER PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.exec_driver_sql("INSERT INTO records (value) VALUES ('committed')")
    return adapter, runtime


def test_file_pool_provides_configured_distinct_connections_and_is_bounded(tmp_path) -> None:
    _, runtime = _database(
        tmp_path,
        pool_size=2,
        max_overflow=0,
        pool_timeout_seconds=0.05,
    )

    with runtime.engine.connect() as first, runtime.engine.connect() as second:
        identities = {
            id(first.connection.dbapi_connection),
            id(second.connection.dbapi_connection),
        }
        assert len(identities) == 2
        with pytest.raises(TimeoutError):
            runtime.engine.connect()


def test_concurrent_read_completes_while_writer_holds_reserved_lock(tmp_path) -> None:
    _, runtime = _database(tmp_path, pool_size=2, max_overflow=0)

    with runtime.engine.connect() as writer:
        writer.exec_driver_sql("BEGIN IMMEDIATE")
        writer.exec_driver_sql("INSERT INTO records (value) VALUES ('uncommitted')")
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(lambda: _read_count(runtime.engine)).result(timeout=1)
        writer.rollback()

    assert result == 1


def test_wal_reader_proceeds_while_writer_holds_exclusive_transaction(tmp_path) -> None:
    _, runtime = _database(tmp_path, journal_mode="wal", pool_size=2, max_overflow=0)

    with runtime.engine.connect() as writer:
        writer.exec_driver_sql("BEGIN EXCLUSIVE")
        writer.exec_driver_sql("INSERT INTO records (value) VALUES ('uncommitted')")
        with ThreadPoolExecutor(max_workers=1) as executor:
            result = executor.submit(lambda: _read_count(runtime.engine)).result(timeout=1)
        writer.rollback()

    assert result == 1


def test_wal_stale_snapshot_write_is_typed_database_busy(tmp_path) -> None:
    adapter, runtime = _database(
        tmp_path,
        journal_mode="wal",
        busy_timeout_seconds=0.1,
        pool_size=2,
        max_overflow=0,
    )

    with runtime.engine.connect() as stale:
        stale.exec_driver_sql("BEGIN")
        assert stale.exec_driver_sql("SELECT count(*) FROM records").scalar_one() == 1
        _write_value(runtime.engine, "newer")
        with pytest.raises(OperationalError) as captured:
            stale.exec_driver_sql("INSERT INTO records (value) VALUES ('stale')")
        stale.rollback()

    classified = adapter.classify_error(captured.value)
    assert classified is not None
    assert classified.code == "database_busy"


def test_second_writer_waits_and_succeeds_after_first_releases_lock(tmp_path) -> None:
    _, runtime = _database(
        tmp_path,
        busy_timeout_seconds=1,
        pool_size=2,
        max_overflow=0,
    )
    attempted = Event()

    @event.listens_for(runtime.engine, "before_cursor_execute")
    def mark_attempt(_connection, _cursor, statement, parameters, _context, _many):
        if parameters == ("second",):
            attempted.set()

    with runtime.engine.connect() as first:
        first.exec_driver_sql("BEGIN IMMEDIATE")
        first.exec_driver_sql("INSERT INTO records (value) VALUES ('first')")
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(_write_value, runtime.engine, "second")
            assert attempted.wait(timeout=10)
            assert not future.done()
            first.commit()
            future.result(timeout=2)

    with runtime.engine.connect() as connection:
        values = connection.exec_driver_sql("SELECT value FROM records ORDER BY id").scalars().all()
    assert values == ["committed", "first", "second"]


def test_second_writer_times_out_with_typed_database_busy(tmp_path) -> None:
    adapter, runtime = _database(
        tmp_path,
        busy_timeout_seconds=0.1,
        pool_size=2,
        max_overflow=0,
    )

    with runtime.engine.connect() as first:
        first.exec_driver_sql("BEGIN IMMEDIATE")
        first.exec_driver_sql("INSERT INTO records (value) VALUES ('first')")
        started = time.monotonic()
        with pytest.raises(OperationalError) as captured:
            _write_value(runtime.engine, "blocked")
        elapsed = time.monotonic() - started
        first.rollback()

    classified = adapter.classify_error(captured.value)
    assert elapsed >= 0.075
    assert classified is not None
    assert classified.code == "database_busy"


def test_locked_endpoint_returns_typed_database_busy_response(tmp_path) -> None:
    adapter = SQLite(
        str(tmp_path / "http-concurrency.db"),
        busy_timeout_seconds=0.05,
        pool_size=2,
        max_overflow=0,
    )
    runtime = Stackemic(
        "sqlite-concurrency",
        stacks=[BusyRecord],
        database=adapter,
        mode="dev",
        schema_management={"mode": "bootstrap"},
        policy_defaults={"auth": {"enabled": False, "required": False}},
        project_root=tmp_path,
    )

    with TestClient(runtime.app) as client, runtime.database_runtime.engine.connect() as first:
        first.exec_driver_sql("BEGIN IMMEDIATE")
        response = client.post("/busy_records/create", json={"value": "blocked"})
        first.rollback()

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "database_busy"
    assert response.json()["detail"]["message"] == "Database is busy"
    assert "locked" not in response.text.lower()


def test_authenticated_locked_endpoint_returns_database_busy(tmp_path) -> None:
    class AuthBusyRecord(Stack(BaseModel)):
        __tablename__ = "authenticated_busy_records"

        value: str
        token_version: int = 0

        @POST("enqueue", auth=True)
        def enqueue(self, value):
            record = AuthBusyRecord(value=value)
            Session.add(record)
            Session.commit()
            return record

    adapter = SQLite(
        str(tmp_path / "authenticated-concurrency.db"),
        busy_timeout_seconds=0.05,
        pool_size=2,
        max_overflow=0,
    )
    jwt_config = JWTConfig(secret_key="test-secret-for-authenticated-lock-check")
    runtime = Stackemic(
        "sqlite-authenticated-concurrency",
        stacks=[AuthBusyRecord],
        database=adapter,
        plugins=[Auth(AuthConfig(jwt=jwt_config, user_model=AuthBusyRecord))],
        mode="dev",
        schema_management={"mode": "bootstrap"},
        project_root=tmp_path,
    )

    with TestClient(runtime.app, raise_server_exceptions=False) as client:
        with runtime.database_runtime.session_local() as session:
            session.add(AuthBusyRecord(id=1, value="principal"))
            session.commit()
        token = JWTProvider(jwt_config).create_access_token({"sub": "1"}, token_version=0)
        with runtime.database_runtime.engine.connect() as first:
            first.exec_driver_sql("BEGIN IMMEDIATE")
            response = client.post(
                "/authenticated_busy_records/enqueue",
                json={"value": "blocked"},
                headers={"Authorization": f"Bearer {token}"},
            )
            first.rollback()
        with runtime.database_runtime.session_local() as session:
            assert [row.value for row in session.query(AuthBusyRecord).all()] == ["principal"]

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "database_busy"
    assert response.json()["detail"]["message"] == "Database is busy"
    assert token not in response.text


def test_busy_timeout_applies_to_every_pool_and_overflow_connection(tmp_path) -> None:
    _, runtime = _database(
        tmp_path,
        busy_timeout_seconds=1.25,
        pool_size=2,
        max_overflow=1,
    )

    with (
        runtime.engine.connect() as first,
        runtime.engine.connect() as second,
        runtime.engine.connect() as overflow,
    ):
        connections = (first, second, overflow)
        assert len({id(item.connection.dbapi_connection) for item in connections}) == 3
        assert [
            item.exec_driver_sql("PRAGMA busy_timeout").scalar_one() for item in connections
        ] == [1_250, 1_250, 1_250]


def _read_count(engine) -> int:
    with engine.connect() as connection:
        return connection.exec_driver_sql("SELECT count(*) FROM records").scalar_one()


def _write_value(engine, value: str) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO records (value) VALUES (?)",
            (value,),
        )


# A child process: two threads that share one prepared statement can end the interpreter.
_SHARED_MEMORY_READS = """
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import text
from stackemic.databases import SQLite

engine = SQLite().build().engine
with engine.begin() as connection:
    connection.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)"))
    for key in range(8):
        connection.execute(text("INSERT INTO users VALUES (:id, :name)"), {"id": key, "name": f"u{key}"})


def read(key):
    for _ in range(500):
        with engine.connect() as connection:
            rows = connection.execute(text("SELECT id, name FROM users WHERE id = :id"), {"id": key})
            assert [tuple(row) for row in rows] == [(key, f"u{key}")]


with ThreadPoolExecutor(8) as pool:
    list(pool.map(read, range(8)))
"""


def test_threads_read_one_in_memory_database_at_the_same_time() -> None:
    completed = subprocess.run(
        [sys.executable, "-c", _SHARED_MEMORY_READS], capture_output=True, text=True, timeout=120
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
