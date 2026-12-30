"""The migration target follows the configuration of the application only."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import Column, Integer, MetaData, Table
from stackemic.runtime.services.schema_management.target import (
    migration_target,
    process_databases,
)


def _instance(project_root: Path, **attributes: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "project_root": project_root,
        "database_url": "sqlite:///data/app.sqlite3",
        "jobs": None,
        "network": None,
        "_hotswap_registry": None,
        "_stacks": [],
        "_plugin_manager": None,
    }
    values.update(attributes)
    values["apps"] = {
        child.name: SimpleNamespace(mount_path=f"/apps/{child.name}")
        for child in values.get("preserved_applications", ())
    }
    return SimpleNamespace(**values)


def test_target_has_no_component_scope_or_version_table(tmp_path: Path) -> None:
    target = migration_target(_instance(tmp_path, jobs=object()))
    assert target.name == "application"
    for name in ("components", "scope", "version_table"):
        assert not hasattr(target, name)


def test_a_merged_application_with_migrations_gives_a_child_target(tmp_path: Path) -> None:
    child = _instance(tmp_path / "child", name="billing", migrations_directory=tmp_path / "child")
    target = migration_target(_instance(tmp_path, merged_applications=(child,)))
    assert [item.name for item in target.children] == ["billing"]


def test_target_database_is_resolved_against_project_root(tmp_path: Path) -> None:
    target = migration_target(_instance(tmp_path))
    assert target.database == (tmp_path / "data" / "app.sqlite3").resolve()
    assert target.project_root == tmp_path
    memory = migration_target(_instance(tmp_path, database_url="sqlite://"))
    assert memory.database is None


def test_plugin_tables_are_application_tables(tmp_path: Path) -> None:
    table = Table("audit_events", MetaData(), Column("id", Integer, primary_key=True))
    manager = SimpleNamespace(plugin_tables=lambda: (SimpleNamespace(table=table),))
    target = migration_target(_instance(tmp_path, _plugin_manager=manager))
    assert set(target.metadata.tables) == {"audit_events"}


def test_process_databases_lists_each_child_before_the_application_that_mounts_it(
    tmp_path: Path,
) -> None:
    leaf = _instance(tmp_path / "leaf", name="leaf")
    first = _instance(tmp_path / "first", name="first", preserved_applications=(leaf,))
    second = _instance(tmp_path / "second", name="second", database_url="sqlite://")
    merged = _instance(tmp_path / "merged", name="merged")
    host = _instance(
        tmp_path,
        name="host",
        merged_applications=(merged,),
        preserved_applications=(first, second),
    )

    databases = process_databases(host)

    assert [(item.name, item.mount_path) for item in databases] == [
        ("leaf", "/apps/first/apps/leaf"),
        ("first", "/apps/first"),
        ("second", "/apps/second"),
        ("host", None),
    ]
    assert databases[0].file == (tmp_path / "leaf" / "data" / "app.sqlite3").resolve()
    assert databases[2].file is None
    # A merged application uses the database of its root.
    assert all(item.instance is not merged for item in databases)
