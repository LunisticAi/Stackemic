"""Status, upgrade, revision, and model comparison on a project with application revisions."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import textwrap
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine, inspect
from sqlalchemy.pool import StaticPool
from stackemic.databases.migrations import (
    MigrationError,
    MigrationTarget,
    build_from_metadata,
    build_from_models,
    create_revision,
    database_engine,
    migration_connection,
    migration_status,
    model_differences,
    project_config,
    upgrade_database,
)
from stackemic.runtime.services.schema_management.target import migration_target

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]

FIRST_REVISION = '''\
"""notes"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "a0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "notes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("title", sa.String(120), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("notes")
'''

CRASH_REVISION = '''\
"""priority, then a crash"""

from __future__ import annotations

import os

import sqlalchemy as sa
from alembic import op

revision = "a0002"
down_revision = "a0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("notes", sa.Column("x", sa.Integer))
    if os.environ.get("STACKEMIC_TEST_CRASH") == "1":
        os._exit(17)


def downgrade() -> None:
    raise NotImplementedError
'''


def _write_revision(project: Path, name: str, source: str) -> None:
    versions = project / "migrations" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    (versions / name).write_text(source, encoding="utf-8")


def _notes_table() -> Table:
    return Table(
        "notes",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("title", String(120), nullable=False),
    )


def _app(project: Path, database: Path | None, tables: list[Table]) -> Any:
    manager = SimpleNamespace(
        plugin_tables=lambda: tuple(SimpleNamespace(table=table) for table in tables)
    )
    return SimpleNamespace(
        name="app",
        project_root=project,
        database_url="sqlite://" if database is None else f"sqlite:///{database}",
        _stacks=[],
        _plugin_manager=manager,
        merged_applications=(),
    )


def _project(tmp_path: Path, tables: list[Table] | None = None) -> tuple[MigrationTarget, Any]:
    project = tmp_path / "project"
    _write_revision(project, "a0001_notes.py", FIRST_REVISION)
    app = _app(
        project, tmp_path / "app.sqlite3", tables if tables is not None else [_notes_table()]
    )
    return migration_target(app), app


def _upgrade(target: MigrationTarget, app: Any):  # type: ignore[no-untyped-def]
    assert target.database is not None
    engine = database_engine(target.database)
    try:
        with migration_connection(engine) as connection:
            return upgrade_database(target, connection, app=app)
    finally:
        engine.dispose()


def _status(target: MigrationTarget):  # type: ignore[no-untyped-def]
    assert target.database is not None
    engine = database_engine(target.database)
    try:
        with engine.connect() as connection:
            return migration_status(target, connection)
    finally:
        engine.dispose()


def _rows(database: Path, sql: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(database)) as connection:
        return [tuple(row) for row in connection.execute(sql).fetchall()]


def test_status_of_new_database_is_pending_then_current(tmp_path: Path) -> None:
    target, app = _project(tmp_path)
    pending = _status(target)
    assert pending.is_current is False
    assert pending.recorded == ()
    assert "a0001" in pending.heads
    _upgrade(target, app)
    current = _status(target)
    assert current.is_current is True
    assert {"a0001", "jobs_0002", "mesh_0006", "hotswap_0001"} <= set(current.recorded)


def test_upgrade_records_every_head_in_alembic_version(tmp_path: Path) -> None:
    target, app = _project(tmp_path)
    assert target.database is not None
    _upgrade(target, app)
    rows = {row[0] for row in _rows(target.database, "SELECT version_num FROM alembic_version")}
    assert {"a0001", "jobs_0002", "mesh_0006", "hotswap_0001"} == rows
    tables = {row[0] for row in _rows(target.database, "SELECT name FROM sqlite_master")}
    assert "_stackemic_framework_version" not in tables
    assert "_stackemic_model_schema" not in tables


def test_upgrade_is_idempotent(tmp_path: Path) -> None:
    target, app = _project(tmp_path)
    assert _upgrade(target, app).changed is True
    assert _upgrade(target, app).changed is False


def test_upgrade_names_the_newer_release_when_the_database_records_an_unknown_revision(
    tmp_path: Path,
) -> None:
    target, app = _project(tmp_path)
    _upgrade(target, app)
    assert target.database is not None
    with closing(sqlite3.connect(target.database)) as connection:
        connection.execute("INSERT INTO alembic_version (version_num) VALUES ('zzz')")
        connection.commit()
    assert _status(target).unknown == ("zzz",)
    with pytest.raises(MigrationError) as raised:
        _upgrade(target, app)
    assert raised.value.code == "migration_alembic_failed"
    assert "newer release" in raised.value.message


def test_create_revision_writes_an_autogenerated_file(tmp_path: Path) -> None:
    table = _notes_table()
    table.append_column(Column("priority", Integer, nullable=True))
    target, app = _project(tmp_path, [table])
    created = create_revision(target, app=app, message="add priority")
    text = created.read_text(encoding="utf-8")
    assert created.parent == target.versions_directory
    assert "batch_alter_table" in text
    assert "priority" in text
    _upgrade(target, app)
    engine = database_engine(target.database)  # type: ignore[arg-type]
    try:
        with engine.connect() as connection:
            assert model_differences(target, connection) == ()
    finally:
        engine.dispose()


def test_model_differences_lists_a_column_that_no_revision_adds(tmp_path: Path) -> None:
    table = _notes_table()
    table.append_column(Column("priority", Integer, nullable=True))
    target, app = _project(tmp_path, [table])
    _upgrade(target, app)
    engine = database_engine(target.database)  # type: ignore[arg-type]
    try:
        with engine.connect() as connection:
            assert len(model_differences(target, connection)) >= 1
    finally:
        engine.dispose()


def test_model_differences_ignore_check_constraints_and_column_order(tmp_path: Path) -> None:
    target, app = _project(tmp_path)
    (target.versions_directory / "a0001_notes.py").write_text(
        FIRST_REVISION.replace(
            """        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("title", sa.String(120), nullable=False),
""",
            """        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("id", sa.Integer, primary_key=True),
        sa.CheckConstraint("length(title) > 0", name="ck_notes_title"),
""",
        ),
        encoding="utf-8",
    )
    _upgrade(target, app)
    engine = database_engine(target.database)  # type: ignore[arg-type]
    try:
        with engine.connect() as connection:
            assert model_differences(target, connection) == ()
    finally:
        engine.dispose()


def test_upgrade_names_alembic_stamp_when_a_model_built_database_meets_its_first_revision(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    app = _app(project, tmp_path / "app.sqlite3", [_notes_table()])
    target = migration_target(app)
    assert target.database is not None
    engine = database_engine(target.database)
    try:
        with migration_connection(engine) as connection:
            build_from_models(target, connection)
    finally:
        engine.dispose()
    create_revision(target, app=app, message="initial schema")
    with pytest.raises(MigrationError) as raised:
        _upgrade(target, app)
    assert raised.value.code == "migration_alembic_failed"
    assert "already exists" in raised.value.message
    assert "alembic stamp heads" in raised.value.message


def test_stamp_heads_then_upgrade_accepts_a_model_built_database(tmp_path: Path) -> None:
    project = tmp_path / "project"
    app = _app(project, tmp_path / "app.sqlite3", [_notes_table()])
    target = migration_target(app)
    assert target.database is not None
    engine = database_engine(target.database)
    try:
        with migration_connection(engine) as connection:
            build_from_models(target, connection)
        create_revision(target, app=app, message="initial schema")
        with migration_connection(engine) as connection:
            command.stamp(project_config(target, app=app, connection=connection), "heads")
        with migration_connection(engine) as connection:
            assert upgrade_database(target, connection, app=app).after.is_current
    finally:
        engine.dispose()


def test_crash_during_upgrade_leaves_the_old_database(tmp_path: Path) -> None:
    target, app = _project(tmp_path)
    assert target.database is not None
    _upgrade(target, app)
    _write_revision(target.project_root, "a0002_crash.py", CRASH_REVISION)
    script = textwrap.dedent(
        """
        import sys
        from pathlib import Path
        from types import SimpleNamespace
        from stackemic.databases.migrations import (
            database_engine, migration_connection, upgrade_database,
        )
        from stackemic.runtime.services.schema_management.target import migration_target
        project, database = Path(sys.argv[1]), Path(sys.argv[2])
        app = SimpleNamespace(
            name="app", project_root=project, database_url=f"sqlite:///{database}",
            _stacks=[], _plugin_manager=None, merged_applications=(),
        )
        target = migration_target(app)
        engine = database_engine(database)
        with migration_connection(engine) as connection:
            upgrade_database(target, connection, app=app)
        """
    )
    completed = subprocess.run(
        [sys.executable, "-c", script, str(target.project_root), str(target.database)],
        env={**os.environ, "STACKEMIC_TEST_CRASH": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 17, completed.stderr
    versions = {row[0] for row in _rows(target.database, "SELECT version_num FROM alembic_version")}
    assert "a0001" in versions and "a0002" not in versions
    assert "x" not in [row[1] for row in _rows(target.database, "PRAGMA table_info(notes)")]
    assert _rows(target.database, "PRAGMA integrity_check") == [("ok",)]
    assert _upgrade(target, app).after.is_current
    assert "x" in [row[1] for row in _rows(target.database, "PRAGMA table_info(notes)")]


def _revision_source(revision: str, down_revision: object, body: str = "pass") -> str:
    return textwrap.dedent(
        f'''\
        """{revision}"""

        import sqlalchemy as sa
        from alembic import op

        revision = {revision!r}
        down_revision = {down_revision!r}
        branch_labels = None
        depends_on = None


        def upgrade() -> None:
            {body}


        def downgrade() -> None:
            pass
        '''
    )


def _broken_project(tmp_path: Path, files: dict[str, str]) -> tuple[MigrationTarget, Any]:
    project = tmp_path / "project"
    for name, source in files.items():
        _write_revision(project, name, source)
    app = _app(project, tmp_path / "app.sqlite3", [])
    return migration_target(app), app


_BROKEN_REVISION_SETS = {
    "missing_down_revision": {"a2.py": _revision_source("a2", "a1")},
    "syntax_error": {"a1.py": "revision = 'a1'\ndown_revision = None\ndef upgrade(:\n"},
    "import_error": {"a1.py": "import stackemic_missing_module\nrevision = 'a1'\n"},
}


@pytest.mark.parametrize("case", sorted(_BROKEN_REVISION_SETS))
def test_invalid_revision_set_is_refused_before_any_write(tmp_path: Path, case: str) -> None:
    target, app = _broken_project(tmp_path, _BROKEN_REVISION_SETS[case])
    assert target.database is not None

    with pytest.raises(MigrationError) as from_status:
        _status(target)
    with pytest.raises(MigrationError) as from_upgrade:
        _upgrade(target, app)

    for raised in (from_status, from_upgrade):
        assert raised.value.code == "migration_alembic_failed"
    assert _rows(target.database, "SELECT name FROM sqlite_master") == []


def test_two_application_heads_are_both_applied_by_upgrade_heads(tmp_path: Path) -> None:
    files = {
        "a1.py": _revision_source("a1", None),
        "b1.py": _revision_source("b1", "a1"),
        "c1.py": _revision_source("c1", "a1"),
    }
    target, app = _broken_project(tmp_path, files)

    _upgrade(target, app)

    status = _status(target)
    assert status.is_current is True
    assert {"b1", "c1"} <= set(status.recorded)


def test_merge_revision_joins_two_heads(tmp_path: Path) -> None:
    files = {
        "a1.py": _revision_source("a1", None),
        "b1.py": _revision_source("b1", "a1"),
        "c1.py": _revision_source("c1", "a1"),
        "d1.py": _revision_source("d1", ("b1", "c1")),
    }
    target, app = _broken_project(tmp_path, files)

    _upgrade(target, app)

    status = _status(target)
    assert status.is_current is True
    assert "d1" in status.recorded and "b1" not in status.recorded


def test_upgrade_after_stamp_runs_only_the_later_revisions(tmp_path: Path) -> None:
    target, app = _project(tmp_path)
    _write_revision(
        target.project_root,
        "a0002_note.py",
        _revision_source("a0002", "a0001", 'op.add_column("notes", sa.Column("note", sa.Text))'),
    )
    assert target.database is not None
    with closing(sqlite3.connect(target.database)) as connection:
        connection.execute(
            "CREATE TABLE notes (id INTEGER NOT NULL PRIMARY KEY, title VARCHAR(120) NOT NULL)"
        )
        connection.execute("INSERT INTO notes (id, title) VALUES (1, 'kept')")
        connection.commit()
    engine = database_engine(target.database)
    try:
        with migration_connection(engine) as connection:
            command.stamp(project_config(target, app=app, connection=connection), "a0001")
    finally:
        engine.dispose()

    _upgrade(target, app)

    assert "a0002" in _status(target).recorded
    assert _rows(target.database, "SELECT id, title, note FROM notes") == [(1, "kept", None)]


REBUILD_PARENT_REVISION = '''\
"""rebuild the parent table"""

import sqlalchemy as sa
from alembic import op

revision = "r0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("parent", recreate="always") as batch:
        batch.alter_column("name", existing_type=sa.Text, nullable=False)


def downgrade() -> None:
    pass
'''


def test_table_rebuild_keeps_child_rows_views_and_foreign_keys(tmp_path: Path) -> None:
    target, app = _broken_project(tmp_path, {"r0001.py": REBUILD_PARENT_REVISION})
    assert target.database is not None
    with closing(sqlite3.connect(target.database)) as connection:
        connection.executescript(
            "CREATE TABLE parent (id INTEGER PRIMARY KEY, name TEXT);"
            "CREATE TABLE child (id INTEGER PRIMARY KEY, "
            "parent_id INTEGER NOT NULL REFERENCES parent (id) ON DELETE CASCADE);"
            "CREATE VIEW child_names AS "
            "SELECT child.id, parent.name FROM child JOIN parent ON parent.id = child.parent_id;"
            "INSERT INTO parent VALUES (1, 'one'), (2, 'two');"
            "INSERT INTO child VALUES (10, 1), (20, 2);"
        )

    _upgrade(target, app)

    assert _rows(target.database, "SELECT id, parent_id FROM child ORDER BY id") == [
        (10, 1),
        (20, 2),
    ]
    assert _rows(target.database, "SELECT id, name FROM child_names ORDER BY id") == [
        (10, "one"),
        (20, "two"),
    ]
    assert _rows(target.database, "PRAGMA foreign_key_check") == []
    with closing(sqlite3.connect(target.database)) as connection:
        connection.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute("INSERT INTO parent (id, name) VALUES (3, NULL)")
        connection.execute("DELETE FROM parent WHERE id = 1")
        assert connection.execute("SELECT id FROM child").fetchall() == [(20,)]


def test_failing_revision_rolls_back_the_whole_chain(tmp_path: Path) -> None:
    target, app = _broken_project(
        tmp_path,
        {
            "a1.py": _revision_source(
                "a1", None, 'op.create_table("t", sa.Column("id", sa.Integer, primary_key=True))'
            ),
            "a2.py": _revision_source("a2", "a1", 'op.execute("INSERT INTO t (id) VALUES (1)")'),
            "a3.py": _revision_source("a3", "a2", 'raise RuntimeError("revision a3 failed")'),
        },
    )
    assert target.database is not None

    with pytest.raises(RuntimeError, match="revision a3 failed"):
        _upgrade(target, app)

    assert _rows(target.database, "SELECT name FROM sqlite_master") == []


def test_build_from_models_creates_the_mapped_tables_of_an_in_memory_database(
    tmp_path: Path,
) -> None:
    target = migration_target(_app(tmp_path, None, [_notes_table()]))
    engine = create_engine("sqlite://", poolclass=StaticPool)
    try:
        with migration_connection(engine) as connection:
            build_from_models(target, connection)
            assert "notes" in inspect(connection).get_table_names()
    finally:
        engine.dispose()


def test_build_from_models_adds_a_new_column_and_keeps_rows(tmp_path: Path) -> None:
    table = _notes_table()
    target = migration_target(_app(tmp_path, None, [table]))
    engine = create_engine("sqlite://", poolclass=StaticPool)
    try:
        with migration_connection(engine) as connection:
            build_from_models(target, connection)
            connection.exec_driver_sql("INSERT INTO notes (id, title) VALUES (1, 'kept')")
            target.metadata.tables["notes"].append_column(
                Column("priority", Integer, nullable=True)
            )
            build_from_models(target, connection)
            assert connection.exec_driver_sql("SELECT title FROM notes").scalar() == "kept"
            columns = {column["name"] for column in inspect(connection).get_columns("notes")}
            assert "priority" in columns
    finally:
        engine.dispose()


def test_build_from_metadata_ignores_the_revisions_of_the_project(tmp_path: Path) -> None:
    target = migration_target(
        _app(tmp_path, None, [_notes_table()]),
    )
    (target.versions_directory).mkdir(parents=True)
    (target.versions_directory / "a0001.py").write_text(FIRST_REVISION, encoding="utf-8")
    assert target.has_application_revisions
    engine = create_engine("sqlite://", poolclass=StaticPool)
    try:
        with migration_connection(engine) as connection:
            build_from_models(target, connection)
            assert inspect(connection).get_table_names() == []
            build_from_metadata(target.metadata, connection)
            assert inspect(connection).get_table_names() == ["notes"]
    finally:
        engine.dispose()


def test_build_from_metadata_leaves_out_the_excluded_tables() -> None:
    metadata = MetaData()
    Table("kept", metadata, Column("id", Integer, primary_key=True))
    Table("versioned_elsewhere", metadata, Column("id", Integer, primary_key=True))
    engine = create_engine("sqlite://", poolclass=StaticPool)
    try:
        with migration_connection(engine) as connection:
            build_from_metadata(metadata, connection, exclude=["versioned_elsewhere"])
            assert inspect(connection).get_table_names() == ["kept"]
    finally:
        engine.dispose()


def test_build_from_models_keeps_no_record(tmp_path: Path) -> None:
    app = _app(tmp_path / "project", tmp_path / "app.sqlite3", [_notes_table()])
    target = migration_target(app)
    assert target.database is not None
    engine = database_engine(target.database)
    try:
        with migration_connection(engine) as connection:
            build_from_models(target, connection)
    finally:
        engine.dispose()
    tables = {row[0] for row in _rows(target.database, "SELECT name FROM sqlite_master")}
    assert "notes" in tables
    assert "alembic_version" not in tables
    assert "_stackemic_model_schema" not in tables


def test_revision_of_a_custom_type_column_imports_the_module_of_the_type(tmp_path: Path) -> None:
    from stackemic.mesh.blobs import BlobRefType

    table = Table(
        "attachments",
        MetaData(),
        Column("id", Integer, primary_key=True),
        Column("blob", BlobRefType(), nullable=True),
    )
    app = _app(tmp_path / "project", tmp_path / "app.sqlite3", [table])
    target = migration_target(app)

    revision = create_revision(target, app=app, message="attachments")
    _upgrade(target, app)

    assert "import stackemic.mesh.blobs" in revision.read_text(encoding="utf-8")
    assert _rows(target.database, "SELECT name FROM sqlite_master WHERE name = 'attachments'")  # type: ignore[arg-type]
