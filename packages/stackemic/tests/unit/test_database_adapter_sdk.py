from __future__ import annotations

import importlib
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from stackemic.databases import (
    DatabaseAdapter,
    DatabaseBuildResult,
    DatabaseContext,
    SQLite,
)


def test_sqlite_implements_database_adapter_contract() -> None:
    adapter = SQLite()

    assert isinstance(adapter, DatabaseAdapter)
    assert adapter.name == "sqlite"

    capabilities = adapter.resolve_capabilities()
    assert capabilities.backend == "sqlite"
    assert capabilities.constraints.primary_key is True
    assert capabilities.constraints.not_null is True
    assert capabilities.constraints.unique is True
    assert capabilities.constraints.check is True
    assert capabilities.constraints.foreign_key is True
    assert capabilities.constraints.composite is True
    assert capabilities.constraints.named is True
    assert capabilities.alter_constraint is False
    assert capabilities.constraint_changes_require_table_rebuild is True
    assert capabilities.indexes.unique is True
    assert capabilities.indexes.composite is True
    assert capabilities.indexes.partial is True


def test_sqlite_build_returns_runtime_with_schema_adapter() -> None:
    runtime = SQLite().build()

    assert isinstance(runtime, DatabaseBuildResult)
    assert runtime.backend_name == "sqlite"
    assert runtime.engine is not None
    assert runtime.session_local is not None
    assert runtime.schema.name == "sqlite"
    assert runtime.capabilities == runtime.schema.capabilities


def test_sqlite_enables_foreign_keys_on_every_connection() -> None:
    runtime = SQLite().build()

    with runtime.engine.connect() as first:
        assert first.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
    with runtime.engine.connect() as second:
        assert second.execute(text("PRAGMA foreign_keys")).scalar_one() == 1


def test_sqlite_classifies_integrity_errors() -> None:
    adapter = SQLite()
    runtime = adapter.build()
    with runtime.engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE classified (id TEXT PRIMARY KEY, value TEXT NOT NULL UNIQUE)"
        )
        connection.exec_driver_sql("INSERT INTO classified (id, value) VALUES ('1', 'same')")

    with pytest.raises(Exception) as captured:
        with runtime.engine.begin() as connection:
            connection.exec_driver_sql("INSERT INTO classified (id, value) VALUES ('2', 'same')")

    classified = adapter.classify_error(captured.value)
    assert classified is not None
    assert classified.code == "unique_violation"


@pytest.mark.parametrize(
    ("statement", "expected_code"),
    [
        (
            "INSERT INTO classified_all (id, parent_id, value, state) "
            "VALUES ('not-null', 'parent', NULL, 'valid')",
            "not_null_violation",
        ),
        (
            "INSERT INTO classified_all (id, parent_id, value, state) "
            "VALUES ('check', 'parent', 'check', 'invalid')",
            "check_violation",
        ),
        (
            "INSERT INTO classified_all (id, parent_id, value, state) "
            "VALUES ('foreign-key', 'missing', 'foreign-key', 'valid')",
            "foreign_key_violation",
        ),
    ],
)
def test_sqlite_classifies_each_integrity_error_family(statement, expected_code) -> None:
    adapter = SQLite()
    runtime = adapter.build()
    with runtime.engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE classified_parent (id TEXT PRIMARY KEY)")
        connection.exec_driver_sql("INSERT INTO classified_parent (id) VALUES ('parent')")
        connection.exec_driver_sql(
            "CREATE TABLE classified_all ("
            "id TEXT PRIMARY KEY, "
            "parent_id TEXT NOT NULL, "
            "value TEXT NOT NULL UNIQUE, "
            "state TEXT NOT NULL, "
            "CONSTRAINT ck_classified_all_state CHECK (state = 'valid'), "
            "CONSTRAINT fk_classified_all_parent FOREIGN KEY(parent_id) "
            "REFERENCES classified_parent(id))"
        )

    with pytest.raises(Exception) as captured:
        with runtime.engine.begin() as connection:
            connection.exec_driver_sql(statement)

    classified = adapter.classify_error(captured.value)
    assert classified is not None
    assert classified.code == expected_code


@pytest.mark.parametrize(
    "code",
    [
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_BUSY | (2 << 8),
        sqlite3.SQLITE_LOCKED | (1 << 8),
    ],
)
def test_sqlite_classifies_busy_and_locked_result_codes(code: int) -> None:
    original = sqlite3.OperationalError("database is locked")
    original.sqlite_errorcode = code
    error = OperationalError("INSERT", {}, original)

    classified = SQLite().classify_error(error)

    assert classified is not None
    assert classified.code == "database_busy"


def test_sqlite_does_not_classify_lock_text_without_sqlite_result_code() -> None:
    assert SQLite().classify_error(RuntimeError("database is locked")) is None


def test_sqlite_readiness_checks_connection_and_foreign_key_enforcement() -> None:
    readiness = SQLite().check_readiness()

    assert readiness.ready is True
    assert "foreign-key enforcement enabled" in readiness.details


def test_sqlite_adapter_instance_cannot_cross_runtime_contexts() -> None:
    adapter = SQLite()
    first = DatabaseContext(app_name="first", mode="test", project_root=Path.cwd())
    second = DatabaseContext(app_name="second", mode="test", project_root=Path.cwd())

    adapter.build(first)

    with pytest.raises(RuntimeError, match="cannot be shared across different"):
        adapter.build(second)


def test_sqlite_readiness_does_not_prevent_runtime_context_binding() -> None:
    adapter = SQLite()
    context = DatabaseContext(
        app_name="runtime",
        mode="test",
        project_root=Path.cwd(),
    )

    assert adapter.check_readiness().ready is True

    assert adapter.build(context).context == context


def test_sqlite_close_releases_file_and_cached_runtime_remains_reusable(tmp_path: Path) -> None:
    database_path = tmp_path / "close.db"
    adapter = SQLite(str(database_path))
    runtime = adapter.build()
    with runtime.engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE lifecycle (id INTEGER PRIMARY KEY)")

    adapter.close()
    payload = database_path.read_bytes()
    database_path.unlink()
    database_path.write_bytes(payload)

    assert adapter.build() is runtime
    with runtime.engine.connect() as connection:
        assert (
            connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE name = 'lifecycle'"
            ).scalar_one()
            == "lifecycle"
        )
    adapter.close()


def test_generic_database_url_surface_is_removed() -> None:
    databases = importlib.import_module("stackemic.databases")

    assert not hasattr(databases, "DatabaseUrl")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("stackemic.databases.url")


def test_resolve_compatibility_surface_is_removed() -> None:
    assert not hasattr(SQLite(), "resolve")
