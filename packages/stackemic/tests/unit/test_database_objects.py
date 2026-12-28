"""Unit tests for the database object contract."""

from __future__ import annotations

import pytest
from sqlalchemy.pool import QueuePool, StaticPool
from stackemic.databases import SQLite


def test_sqlite_defaults_to_in_memory_sqlite_url() -> None:
    resolved = SQLite().build()

    assert resolved.db_url == "sqlite://"
    assert resolved.backend_name == "sqlite"
    assert resolved.engine is not None
    assert isinstance(resolved.engine.pool, StaticPool)


def test_sqlite_empty_path_defaults_to_in_memory() -> None:
    resolved = SQLite("").build()

    assert resolved.db_url == "sqlite://"
    assert isinstance(resolved.engine.pool, StaticPool)


def test_sqlite_memory_alias_uses_memory_url() -> None:
    resolved = SQLite(":memory:").build()

    assert resolved.db_url == "sqlite:///:memory:"
    assert isinstance(resolved.engine.pool, StaticPool)


def test_sqlite_path_uses_file_database_path() -> None:
    resolved = SQLite("app.db").build()

    assert resolved.db_url == "sqlite:///app.db"
    assert not isinstance(resolved.engine.pool, StaticPool)


def test_sqlite_preserves_configured_driver_busy_timeout(tmp_path) -> None:
    resolved = SQLite(
        str(tmp_path / "configured-timeout.db"),
        engine_options={"connect_args": {"timeout": 12.5}},
    ).build()

    with resolved.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 12_500


def test_sqlite_typed_options_configure_file_pool_and_busy_timeout(tmp_path) -> None:
    resolved = SQLite(
        str(tmp_path / "typed-options.db"),
        busy_timeout_seconds=12.5,
        pool_size=2,
        max_overflow=0,
        pool_timeout_seconds=7.5,
    ).build()

    assert isinstance(resolved.engine.pool, QueuePool)
    assert resolved.engine.pool.size() == 2
    assert resolved.engine.pool._max_overflow == 0
    assert resolved.engine.pool._timeout == 7.5
    with resolved.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 12_500


def test_sqlite_raw_engine_options_remain_available_for_advanced_use(tmp_path) -> None:
    resolved = SQLite(
        str(tmp_path / "raw-options.db"),
        engine_options={
            "connect_args": {"timeout": 1.25},
            "pool_size": 2,
            "max_overflow": 1,
            "pool_timeout": 3.5,
        },
    ).build()

    assert isinstance(resolved.engine.pool, QueuePool)
    assert resolved.engine.pool.size() == 2
    assert resolved.engine.pool._max_overflow == 1
    assert resolved.engine.pool._timeout == 3.5
    with resolved.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 1_250


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"busy_timeout_seconds": True}, "busy_timeout_seconds must be a finite number > 0"),
        ({"busy_timeout_seconds": "1"}, "busy_timeout_seconds must be a finite number > 0"),
        ({"busy_timeout_seconds": 0}, "busy_timeout_seconds must be a finite number > 0"),
        ({"busy_timeout_seconds": -1}, "busy_timeout_seconds must be a finite number > 0"),
        (
            {"busy_timeout_seconds": float("inf")},
            "busy_timeout_seconds must be a finite number > 0",
        ),
        ({"pool_size": True}, "pool_size must be an integer >= 1"),
        ({"pool_size": 2.0}, "pool_size must be an integer >= 1"),
        ({"pool_size": 0}, "pool_size must be an integer >= 1"),
        ({"max_overflow": True}, "max_overflow must be an integer >= 0"),
        ({"max_overflow": "0"}, "max_overflow must be an integer >= 0"),
        ({"max_overflow": -1}, "max_overflow must be an integer >= 0"),
        ({"pool_timeout_seconds": "1"}, "pool_timeout_seconds must be a finite number > 0"),
        ({"pool_timeout_seconds": 0}, "pool_timeout_seconds must be a finite number > 0"),
        ({"pool_timeout_seconds": -1}, "pool_timeout_seconds must be a finite number > 0"),
        (
            {"pool_timeout_seconds": float("nan")},
            "pool_timeout_seconds must be a finite number > 0",
        ),
    ],
)
def test_sqlite_typed_options_fail_during_construction(options, message) -> None:
    with pytest.raises((TypeError, ValueError), match=message):
        SQLite("invalid.db", **options)


@pytest.mark.parametrize(
    ("typed", "engine_options", "message"),
    [
        (
            {"busy_timeout_seconds": 1},
            {"connect_args": {"timeout": 1}},
            "busy_timeout_seconds conflicts with engine_options.connect_args.timeout",
        ),
        ({"pool_size": 2}, {"pool_size": 2}, "pool_size conflicts with engine_options.pool_size"),
        (
            {"max_overflow": 0},
            {"max_overflow": 0},
            "max_overflow conflicts with engine_options.max_overflow",
        ),
        (
            {"pool_timeout_seconds": 1},
            {"pool_timeout": 1},
            "pool_timeout_seconds conflicts with engine_options.pool_timeout",
        ),
        ({"pool_size": 2}, {"poolclass": QueuePool}, "typed pool options conflict"),
        ({"max_overflow": 0}, {"pool": object()}, "typed pool options conflict"),
    ],
)
def test_sqlite_typed_options_reject_raw_engine_conflicts(typed, engine_options, message) -> None:
    with pytest.raises(ValueError, match=message):
        SQLite("conflict.db", engine_options=engine_options, **typed)


@pytest.mark.parametrize("database", [None, "", ":memory:"])
def test_sqlite_in_memory_rejects_typed_pool_configuration(database) -> None:
    with pytest.raises(ValueError, match="typed pool options require file-backed SQLite"):
        SQLite(database, pool_size=2)


def test_sqlite_in_memory_accepts_typed_busy_timeout() -> None:
    resolved = SQLite(busy_timeout_seconds=1.25).build()

    assert isinstance(resolved.engine.pool, StaticPool)
    with resolved.engine.connect() as connection:
        assert connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one() == 1_250


def test_sqlite_explicit_db_url() -> None:
    resolved = SQLite(db_url="sqlite:///./custom.db").build()

    assert resolved.db_url == "sqlite:///./custom.db"


def test_sqlite_non_sqlite_url_is_rejected() -> None:
    with pytest.raises(ValueError, match="SQLite only supports sqlite URLs."):
        SQLite(db_url="postgresql://localhost/test").build()


def test_sqlite_session_factory_returns_context_bound_session() -> None:
    resolved = SQLite().build()
    session = resolved.session_factory()
    db = next(session)
    assert db is not None
    with pytest.raises(StopIteration):
        next(session)


def test_engines_hide_sql_parameters(tmp_path) -> None:
    from sqlalchemy import text
    from sqlalchemy.exc import IntegrityError
    from stackemic.databases.migrations.connection import database_engine

    secret = "super-secret-parameter-value"
    resolved = SQLite(
        str(tmp_path / "hidden-parameters.db"),
        engine_options={"hide_parameters": False},
    ).build()
    migration_engine = database_engine(tmp_path / "migration-parameters.db")

    assert resolved.engine.hide_parameters is True
    assert migration_engine.hide_parameters is True

    for engine in (resolved.engine, migration_engine):
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE secrets (value TEXT UNIQUE)"))
            connection.execute(
                text("INSERT INTO secrets (value) VALUES (:value)"), {"value": secret}
            )
        with pytest.raises(IntegrityError) as excinfo:
            with engine.begin() as connection:
                connection.execute(
                    text("INSERT INTO secrets (value) VALUES (:value)"), {"value": secret}
                )
        assert secret not in str(excinfo.value)
