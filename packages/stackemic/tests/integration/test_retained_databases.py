"""Retained databases of earlier releases upgrade to the head of their project and keep their rows."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from sqlalchemy.engine import Connection
from stackemic.databases.migrations import (
    UpgradeResult,
    database_engine,
    migration_connection,
    project_config,
    upgrade_database,
)
from stackemic.runtime.services.schema_management.target import migration_target

from ._migration_helpers import (
    RetainedMigrationCase,
    copy_retained_database,
    retained_migration_cases,
)

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]

CASES = retained_migration_cases()
STACKEMIC_TABLE_PREFIX = "_stackemic_"


def _upgrade(case: RetainedMigrationCase, database: Path) -> UpgradeResult:
    app = SimpleNamespace(
        name="retained",
        project_root=case.project_root,
        database_url=f"sqlite:///{database}",
        _stacks=[],
        _plugin_manager=None,
        merged_applications=(),
    )
    target = migration_target(app)
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            if not _has_table(connection, "alembic_version"):
                # An application database that no revision created is adopted at the revision
                # that matches its schema, as `alembic stamp <revision>` does.
                config = project_config(target, app=app, connection=connection)
                command.stamp(config, case.source_revision)
            return upgrade_database(target, connection, app=app)
    finally:
        engine.dispose()


def _has_table(connection: Connection, name: str) -> bool:
    return (
        connection.exec_driver_sql(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).first()
        is not None
    )


def _row_counts(database: Path) -> dict[str, int]:
    with closing(sqlite3.connect(database)) as connection:
        names = [
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            )
            if row[0] != "alembic_version" and not str(row[0]).startswith(STACKEMIC_TABLE_PREFIX)
        ]
        return {
            name: int(connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0])
            for name in names
        }


def test_there_are_retained_cases() -> None:
    assert {case.fixture_id for case in CASES} == {"rules-v1", "runtime-mapping-2025-12"}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.fixture_id)
def test_retained_database_upgrades_to_head(case: RetainedMigrationCase, tmp_path: Path) -> None:
    database = copy_retained_database(case, tmp_path)

    result = _upgrade(case, database)

    assert case.head_revision in result.after.recorded
    assert result.after.is_current
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.fixture_id)
def test_retained_database_rows_are_kept(case: RetainedMigrationCase, tmp_path: Path) -> None:
    database = copy_retained_database(case, tmp_path)
    before = _row_counts(database)
    assert before

    _upgrade(case, database)

    after = _row_counts(database)
    assert {name: after[name] for name in before} == before
