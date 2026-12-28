"""Development start without revisions, the first revision, and merged application revisions."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from stackemic import BaseModel, SchemaManagementConfig, Stack, Stackemic
from stackemic.databases import SQLite
from stackemic.databases.migrations import (
    create_revision,
    migration_connection,
    project_config,
)
from stackemic.runtime.boot.schema_startup import initialize_managed_schema_if_needed
from stackemic.runtime.services.schema_management.errors import SchemaValidationError
from stackemic.runtime.services.schema_management.target import migration_target
from stackemic.schema import Mapped, String, mapped_column
from stackemic.tooling.migrations.upgrade import upgrade_application_database

pytestmark = [pytest.mark.integration, pytest.mark.migration_lifecycle]


def _model(name: str, table: str) -> type[BaseModel]:
    return type(
        name,
        (BaseModel,),
        {
            "__tablename__": table,
            "__annotations__": {"name": Mapped[str]},
            "name": mapped_column(String(100), nullable=False),
        },
    )


DevNote = _model("DevNote", "dev_notes")
DevTag = _model("DevTag", "dev_tags")
RootItem = _model("RootItem", "root_items")
ChildItem = _model("ChildItem", "child_items")


def _revision(revision: str, table: str | None, down: str | None = None) -> str:
    body = (
        f"""    op.create_table(
        "{table}",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
    )"""
        if table
        else "    pass"
    )
    return f'''"""{revision}"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "{revision}"
down_revision = {down!r}
branch_labels = None
depends_on = None


def upgrade() -> None:
{body}


def downgrade() -> None:
    raise NotImplementedError
'''


def _write(migrations: Path, revision: str, table: str | None, down: str | None = None) -> None:
    versions = migrations / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    (versions / f"{revision}.py").write_text(_revision(revision, table, down), encoding="utf-8")


def _query(database: Path, sql: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(database)) as connection:
        return [tuple(row) for row in connection.execute(sql).fetchall()]


def _tables(database: Path) -> set[str]:
    return {
        str(row[0])
        for row in _query(database, "SELECT name FROM sqlite_master WHERE type = 'table'")
    }


FRAMEWORK_HEADS = {"hotswap_0001", "jobs_0002", "mesh_0006"}


def _versions(database: Path) -> list[str]:
    """The application and merged revisions in alembic_version, without the framework heads."""

    if "alembic_version" not in _tables(database):
        return []
    rows = _query(database, "SELECT version_num FROM alembic_version")
    return sorted(str(row[0]) for row in rows if row[0] not in FRAMEWORK_HEADS)


def _stamp_heads(database: Path, models: list[type[BaseModel]]) -> None:
    """alembic stamp heads, on the database of the application."""

    app = _app(database, models)
    try:
        with migration_connection(app.database_runtime.engine) as connection:
            config = project_config(migration_target(app), app=app, connection=connection)
            command.stamp(config, "heads")
    finally:
        app.database_runtime.engine.dispose()


def _app(
    database: Path, models: list[type[BaseModel]], *, schema: str = "bootstrap", **options: Any
) -> Stackemic:
    return Stackemic(
        "dev-schema",
        stacks=[Stack(model) for model in models],
        database=SQLite(str(database)),
        mode="dev" if schema == "bootstrap" else "prod",
        schema_management=SchemaManagementConfig(mode=schema),
        project_root=database.parent,
        **options,
    )


def _start(app: Stackemic) -> None:
    try:
        initialize_managed_schema_if_needed(app)
    finally:
        app.database_runtime.engine.dispose()


def _child(migrations: Path | None) -> Stackemic:
    options: dict[str, Any] = {} if migrations is None else {"migrations": migrations}
    return Stackemic("child", stacks=[Stack(ChildItem)], database=SQLite(), **options)


def _root(database: Path, child: Stackemic, *, schema: str = "bootstrap") -> Stackemic:
    return _app(database, [RootItem], schema=schema, apps=[child], apps_modes={"child": "merge"})


# ---------------------------------------------------------------- development without revisions


def test_bootstrap_builds_a_file_database_from_the_models_without_revisions(tmp_path: Path) -> None:
    database = tmp_path / "app.db"

    _start(_app(database, [DevNote]))

    assert "dev_notes" in _tables(database)
    assert _versions(database) == []
    assert FRAMEWORK_HEADS == {
        str(row[0]) for row in _query(database, "SELECT version_num FROM alembic_version")
    }
    assert not (tmp_path / "migrations").exists()


def test_bootstrap_adds_a_new_model_table_to_a_model_built_database(tmp_path: Path) -> None:
    database = tmp_path / "app.db"
    _start(_app(database, [DevNote]))
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "INSERT INTO dev_notes (id, created_at, updated_at, name) "
            "VALUES ('n1', '2026-01-01', '2026-01-01', 'kept')"
        )

    _start(_app(database, [DevNote, DevTag]))

    assert {"dev_notes", "dev_tags"} <= _tables(database)
    assert _query(database, "SELECT name FROM dev_notes") == [("kept",)]


def test_the_first_revision_after_a_model_built_start_names_alembic_stamp(tmp_path: Path) -> None:
    database = tmp_path / "app.db"
    _start(_app(database, [DevNote]))
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "INSERT INTO dev_notes (id, created_at, updated_at, name) "
            "VALUES ('n1', '2026-01-01', '2026-01-01', 'kept')"
        )
    app = _app(database, [DevNote])
    try:
        written = create_revision(migration_target(app), app=app, message="initial schema")
    finally:
        app.database_runtime.engine.dispose()
    head = written.name.split("_", 1)[0]

    with pytest.raises(SchemaValidationError) as raised:
        _start(_app(database, [DevNote]))
    assert raised.value.code == "migration_alembic_failed"
    assert "alembic stamp heads" in str(raised.value)

    _stamp_heads(database, [DevNote])
    _start(_app(database, [DevNote]))

    assert _versions(database) == [head]
    assert _query(database, "SELECT name FROM dev_notes") == [("kept",)]
    # The stamped database is a revision database now: verify startup accepts it.
    _start(_app(database, [DevNote], schema="verify"))


def test_a_development_start_warns_with_the_alembic_revision_command_when_the_models_change(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    database = tmp_path / "app.db"
    _write(tmp_path / "migrations", "r0001", "dev_notes")
    _start(_app(database, [DevNote]))

    with caplog.at_level("WARNING", logger="stackemic.schema"):
        _start(_app(database, [DevNote, DevTag]))

    assert 'alembic revision --autogenerate -m "<change>"' in caplog.text


def test_verify_startup_refuses_a_model_built_database_without_revisions(tmp_path: Path) -> None:
    database = tmp_path / "app.db"
    _start(_app(database, [DevNote]))

    with pytest.raises(SchemaValidationError) as raised:
        _start(_app(database, [DevNote], schema="verify"))

    assert raised.value.code == "schema_revisions_missing"


# ---------------------------------------------------------------- merged child applications


def test_a_merged_application_keeps_its_heads_in_alembic_version(tmp_path: Path) -> None:
    child_migrations = tmp_path / "child" / "migrations"
    _write(child_migrations, "c0001", "child_items")
    _write(tmp_path / "migrations", "r0001", "root_items")
    database = tmp_path / "app.db"

    _start(_root(database, _child(child_migrations)))

    assert {"root_items", "child_items"} <= _tables(database)
    assert _versions(database) == ["c0001", "r0001"]
    # Verify startup reads both histories and accepts them at head.
    _start(_root(database, _child(child_migrations), schema="verify"))


def test_verify_startup_refuses_a_merged_child_behind_its_head(tmp_path: Path) -> None:
    child_migrations = tmp_path / "child" / "migrations"
    _write(child_migrations, "c0001", "child_items")
    _write(tmp_path / "migrations", "r0001", "root_items")
    database = tmp_path / "app.db"
    _start(_root(database, _child(child_migrations)))
    _write(child_migrations, "c0002", None, down="c0001")

    with pytest.raises(SchemaValidationError) as raised:
        _start(_root(database, _child(child_migrations), schema="verify"))

    assert raised.value.code == "schema_not_ready"


def test_migrate_upgrade_reports_the_merged_child_history(tmp_path: Path) -> None:
    child_migrations = tmp_path / "child" / "migrations"
    _write(child_migrations, "c0001", "child_items")
    _write(tmp_path / "migrations", "r0001", "root_items")
    root = _root(tmp_path / "app.db", _child(child_migrations), schema="verify")
    try:
        receipt = upgrade_application_database(root)
    finally:
        root.database_runtime.engine.dispose()

    assert receipt["outcome"] == "applied"
    assert {"r0001", "c0001"} <= set(receipt["after"]["recorded"])
    assert receipt["after"]["current"] is True


def test_migrate_upgrade_of_a_merged_child_without_revisions_leaves_the_refusal_to_verify_start(
    tmp_path: Path,
) -> None:
    child_migrations = tmp_path / "child" / "migrations"
    _write(tmp_path / "migrations", "r0001", "root_items")
    root = _root(tmp_path / "app.db", _child(child_migrations), schema="verify")
    try:
        receipt = upgrade_application_database(root)
    finally:
        root.database_runtime.engine.dispose()
    assert receipt["after"]["current"] is True

    with pytest.raises(SchemaValidationError) as raised:
        _start(_root(tmp_path / "app.db", _child(child_migrations), schema="verify"))
    assert raised.value.code == "schema_revisions_missing"


def test_the_root_revision_leaves_out_the_tables_of_a_merged_child(tmp_path: Path) -> None:
    child_migrations = tmp_path / "child" / "migrations"
    _write(child_migrations, "c0001", "child_items")
    root = _root(tmp_path / "app.db", _child(child_migrations))
    try:
        written = create_revision(migration_target(root), app=root, message="initial schema")
    finally:
        root.database_runtime.engine.dispose()

    source = written.read_text(encoding="utf-8")
    assert written.parent == tmp_path / "migrations" / "versions"
    assert "root_items" in source
    assert "child_items" not in source


def test_a_merged_child_without_migrations_belongs_to_the_root(tmp_path: Path) -> None:
    root = _root(tmp_path / "app.db", _child(None))
    try:
        written = create_revision(migration_target(root), app=root, message="initial schema")
    finally:
        root.database_runtime.engine.dispose()

    source = written.read_text(encoding="utf-8")
    assert "root_items" in source
    assert "child_items" in source


def test_bootstrap_builds_a_merged_child_without_revisions_from_its_models(tmp_path: Path) -> None:
    child_migrations = tmp_path / "child" / "migrations"
    _write(tmp_path / "migrations", "r0001", "root_items")
    database = tmp_path / "app.db"

    _start(_root(database, _child(child_migrations)))

    assert {"root_items", "child_items"} <= _tables(database)
    assert _versions(database) == ["r0001"]
    with pytest.raises(SchemaValidationError) as raised:
        _start(_root(database, _child(child_migrations), schema="verify"))
    assert raised.value.code == "schema_revisions_missing"
    assert str(child_migrations / "versions") in str(raised.value)


def test_a_relative_migrations_directory_is_resolved_against_the_project_root(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path / "app.db", [DevNote], migrations="schema")
    try:
        assert migration_target(app).versions_directory == tmp_path / "schema" / "versions"
    finally:
        app.database_runtime.engine.dispose()
