"""The helpers that an Alembic env.py of a Stackemic project calls, and the revision hook."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from alembic.config import Config
from alembic.operations import ops as alembic_ops
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import Column, Integer, MetaData, String, Table, create_engine
from stackemic.databases.migrations import MigrationError
from stackemic.databases.migrations.config import ENVIRONMENT_DIRECTORY
from stackemic.databases.migrations.env_support import revision_directives
from stackemic.migrations import connect, load_application, stackemic_metadata, stackemic_options
from stackemic.runtime.services.schema_management.target import migration_target

REVISION = """\
revision = "{revision}"
down_revision = {down}
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
"""


def _app(project: Path, tables: list[Table], *, database: bool = True, **extra: Any) -> Any:
    manager = SimpleNamespace(
        plugin_tables=lambda: tuple(SimpleNamespace(table=table) for table in tables)
    )
    return SimpleNamespace(
        name="app",
        project_root=project,
        database_url=f"sqlite:///{project / 'app.db'}" if database else "sqlite://",
        _stacks=[],
        _plugin_manager=manager,
        merged_applications=extra.get("merged_applications", ()),
        migrations_directory=extra.get("migrations_directory"),
    )


def _table(name: str = "notes") -> Table:
    return Table(
        name, MetaData(), Column("id", Integer, primary_key=True), Column("title", String(20))
    )


def test_load_application_returns_the_application_that_stackemic_passed() -> None:
    sentinel = object()
    config = Config()
    config.attributes["stackemic_application"] = sentinel
    assert load_application(config, "nowhere:app") is sentinel


def test_stackemic_metadata_leaves_out_merged_tables(tmp_path: Path) -> None:
    child = _app(tmp_path / "child", [_table("billing")], migrations_directory=tmp_path / "child")
    child.name = "billing"
    app = _app(tmp_path, [_table("notes")], merged_applications=(child,))
    assert set(stackemic_metadata(app).tables) == {"notes"}


def test_stackemic_options_name_the_alembic_hooks(tmp_path: Path) -> None:
    options = stackemic_options(_app(tmp_path, [_table()]))
    assert set(options) == {
        "include_object",
        "render_as_batch",
        "render_item",
        "compare_type",
        "autogenerate_plugins",
        "process_revision_directives",
    }
    assert options["render_as_batch"] is True


def test_connect_uses_the_connection_that_stackemic_passed(tmp_path: Path) -> None:
    config = Config()
    sentinel = object()
    config.attributes["connection"] = sentinel
    with connect(config, _app(tmp_path, [])) as connection:
        assert connection is sentinel


def test_connect_opens_the_migration_connection_of_the_application_database(
    tmp_path: Path,
) -> None:
    with connect(Config(), _app(tmp_path, [])) as connection:
        assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 0


def test_connect_refuses_an_in_memory_application(tmp_path: Path) -> None:
    with pytest.raises(MigrationError) as raised:
        with connect(Config(), _app(tmp_path, [], database=False)):
            pass
    assert raised.value.code == "migration_database_not_file"
    assert "file database" in raised.value.message


def _script_directory(versions: Path) -> ScriptDirectory:
    config = Config()
    config.set_main_option("script_location", str(ENVIRONMENT_DIRECTORY))
    config.set_main_option("path_separator", "newline")
    config.set_main_option(
        "version_locations", f"{versions}\nstackemic.databases.migrations:framework"
    )
    return ScriptDirectory.from_config(config)


def _write(versions: Path, revision: str, down: str | None) -> None:
    versions.mkdir(parents=True, exist_ok=True)
    (versions / f"{revision}.py").write_text(
        REVISION.format(revision=revision, down=repr(down)), encoding="utf-8"
    )


def _run_hook(
    tmp_path: Path,
    *,
    head: str | None = "head",
    tables: list[Table] | None = None,
    existing: bool = False,
) -> alembic_ops.MigrationScript:
    app = _app(tmp_path, tables if tables is not None else [_table()])
    target = migration_target(app)
    script = alembic_ops.MigrationScript(
        "rev",
        alembic_ops.UpgradeOps(),
        alembic_ops.DowngradeOps(),
        head=head,
        version_path=None,
    )
    engine = create_engine("sqlite://")
    try:
        with engine.connect() as connection:
            if existing:
                connection.exec_driver_sql(
                    "CREATE TABLE notes (id INTEGER PRIMARY KEY, title TEXT)"
                )
            context = SimpleNamespace(
                script=_script_directory(target.versions_directory), connection=connection
            )
            revision_directives(target)(context, None, [script])
    finally:
        engine.dispose()
    return script


def test_hook_bases_a_revision_on_the_application_head(tmp_path: Path) -> None:
    _write(tmp_path / "migrations" / "versions", "a1", None)
    script = _run_hook(tmp_path)
    assert script.head == "a1"
    assert Path(script.version_path) == (tmp_path / "migrations" / "versions").resolve()


def test_hook_treats_the_head_of_the_alembic_command_line_as_not_given(tmp_path: Path) -> None:
    _write(tmp_path / "migrations" / "versions", "a1", None)
    script = _run_hook(tmp_path, head=None)
    assert script.head == "a1"


def test_hook_keeps_a_head_that_the_user_gave(tmp_path: Path) -> None:
    _write(tmp_path / "migrations" / "versions", "a1", None)
    assert _run_hook(tmp_path, head="mesh_0002").head == "mesh_0002"


@pytest.mark.parametrize("existing", [False, True])
def test_hook_writes_the_first_revision_from_an_empty_schema(
    tmp_path: Path, existing: bool
) -> None:
    (tmp_path / "migrations" / "versions").mkdir(parents=True)
    script = _run_hook(tmp_path, existing=existing)
    assert script.head == "base"
    creates = [op for op in script.upgrade_ops.ops if isinstance(op, alembic_ops.CreateTableOp)]
    assert [op.table_name for op in creates] == ["notes"]


def test_hook_refuses_two_application_heads_and_names_alembic_merge(tmp_path: Path) -> None:
    versions = tmp_path / "migrations" / "versions"
    _write(versions, "a1", None)
    _write(versions, "b1", None)
    with pytest.raises(CommandError) as raised:
        _run_hook(tmp_path)
    message = str(raised.value)
    assert 'alembic merge -m "merge"' in message
    assert "a1" in message and "b1" in message


def test_sqlite3_is_importable() -> None:
    assert sqlite3.sqlite_version
