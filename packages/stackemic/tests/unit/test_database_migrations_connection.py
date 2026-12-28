"""The write-transaction recipe, the migration target, and the Alembic configuration."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import MetaData, Table, create_engine
from sqlalchemy.pool import StaticPool
from stackemic.databases.migrations import (
    MigrationError,
    MigrationTarget,
    application_metadata,
    database_engine,
    migration_connection,
    project_config,
)


def _pragma(connection, name: str) -> int:  # type: ignore[no-untyped-def]
    return int(connection.exec_driver_sql(f"PRAGMA {name}").scalar_one())


def test_migration_connection_restores_connection_settings(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'a.sqlite3'}", poolclass=StaticPool)
    with engine.connect() as probe:
        probe.exec_driver_sql("PRAGMA foreign_keys=ON")
        probe.commit()
        assert _pragma(probe, "foreign_keys") == 1
        probe.rollback()
        with migration_connection(engine) as connection:
            assert _pragma(connection, "foreign_keys") == 0
            assert _pragma(connection, "legacy_alter_table") == 1
        assert _pragma(probe, "foreign_keys") == 1
        assert _pragma(probe, "legacy_alter_table") == 0


def test_migration_connection_rolls_back_on_error(tmp_path: Path) -> None:
    engine = database_engine(tmp_path / "a.sqlite3")
    with pytest.raises(RuntimeError, match="boom"):
        with migration_connection(engine) as connection:
            connection.exec_driver_sql("CREATE TABLE created (id INTEGER)")
            raise RuntimeError("boom")
    with engine.connect() as connection:
        names = connection.exec_driver_sql("SELECT name FROM sqlite_master").scalars().all()
    assert "created" not in names


def _orphan_database(tmp_path: Path) -> Path:
    """A database that already holds an orphan row, created outside the recipe."""

    database = tmp_path / "orphan.sqlite3"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE parent (id INTEGER PRIMARY KEY)")
        connection.execute(
            "CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER REFERENCES parent(id))"
        )
        connection.execute("INSERT INTO child (id, parent_id) VALUES (1, 99)")
        connection.commit()
    return database


def test_migration_connection_fails_only_on_new_foreign_key_violations(tmp_path: Path) -> None:
    database = _orphan_database(tmp_path)
    engine = database_engine(database)
    with migration_connection(engine):
        pass
    with pytest.raises(MigrationError) as raised:
        with migration_connection(engine) as connection:
            connection.exec_driver_sql("INSERT INTO child (id, parent_id) VALUES (2, 98)")
    assert raised.value.code == "migration_foreign_key_violation"
    with engine.connect() as connection:
        ids = connection.exec_driver_sql("SELECT id FROM child ORDER BY id").scalars().all()
    assert ids == [1]


def test_database_engine_keeps_url_characters_literal(tmp_path: Path) -> None:
    directory = tmp_path / "a#1?x=%20"
    directory.mkdir()
    database = directory / "db.sqlite3"
    engine = database_engine(database)
    with migration_connection(engine) as connection:
        connection.exec_driver_sql("CREATE TABLE t (id INTEGER)")
    assert database.is_file()


def test_application_metadata_refuses_reserved_names() -> None:
    with pytest.raises(MigrationError) as raised:
        application_metadata([Table("_stackemic_x", MetaData())])
    assert raised.value.code == "migration_reserved_table_name"


def test_target_detects_revisions(tmp_path: Path) -> None:
    target = MigrationTarget(project_root=tmp_path, database=None, metadata=MetaData())
    assert target.has_application_revisions is False
    versions = tmp_path / "migrations" / "versions"
    versions.mkdir(parents=True)
    (versions / "__init__.py").write_text("")
    assert target.has_application_revisions is False
    (versions / "x.py").write_text("")
    assert target.has_application_revisions is True


def test_config_escapes_percent_in_paths(tmp_path: Path) -> None:
    root = tmp_path / "100%done"
    target = MigrationTarget(project_root=root, database=None, metadata=MetaData())
    config = project_config(target)
    assert config.get_version_locations_list()[0] == str(root / "migrations" / "versions")


def test_config_keeps_paths_with_path_separators_whole(tmp_path: Path) -> None:
    root = tmp_path / "release:2026;a"
    target = MigrationTarget(project_root=root, database=None, metadata=MetaData())
    config = project_config(target)
    assert config.get_version_locations_list()[0] == str(root / "migrations" / "versions")


@pytest.mark.parametrize(
    ("database_url", "expected"),
    [
        ("sqlite:///data/app.db", "data/app.db"),
        ("sqlite:///file:data/app.db?uri=true", "data/app.db"),
        ("sqlite:///file:data/my%20app.db?mode=rwc&uri=true", "data/my app.db"),
        ("sqlite:///data/my%20app.db", "data/my%20app.db"),
        ("sqlite:///file:mem1?mode=memory&cache=shared&uri=true", None),
        ("sqlite:///file::memory:?uri=true", None),
        ("sqlite:///:memory:", None),
        ("sqlite://", None),
    ],
)
def test_migration_target_is_the_file_that_the_sqlite_adapter_opens(
    tmp_path: Path, database_url: str, expected: str | None
) -> None:
    from types import SimpleNamespace

    from stackemic.databases.sqlite import _resolve_sqlite_url
    from stackemic.runtime.services.schema_management.target import sqlite_database_path

    runtime_url = _resolve_sqlite_url(db_path=None, db_url=database_url, project_root=tmp_path)

    for url in (database_url, runtime_url):
        resolved = sqlite_database_path(SimpleNamespace(database_url=url, project_root=tmp_path))
        assert resolved == (None if expected is None else (tmp_path / expected).resolve()), url
