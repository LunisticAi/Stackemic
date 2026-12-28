"""The Alembic files that stackemic init and stackemic migrate init write."""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from stackemic.databases.migrations import MigrationError, project_config
from stackemic.runtime.services.schema_management.project_files import (
    import_root,
    write_project_files,
)
from stackemic.runtime.services.schema_management.target import migration_target


def _app(project: Path, **extra: Any) -> Any:
    return SimpleNamespace(
        name="app",
        project_root=project,
        database_url=f"sqlite:///{project / 'app.db'}",
        _stacks=[],
        _plugin_manager=None,
        merged_applications=extra.get("merged_applications", ()),
        migrations_directory=extra.get("migrations_directory"),
    )


def test_project_files_are_the_four_alembic_paths(tmp_path: Path) -> None:
    written = write_project_files(tmp_path, "app:api")
    assert written == (
        tmp_path / "alembic.ini",
        tmp_path / "migrations" / "env.py",
        tmp_path / "migrations" / "script.py.mako",
        tmp_path / "migrations" / "versions",
    )
    assert all(path.exists() for path in written)


def test_project_ini_lists_the_framework_revisions(tmp_path: Path) -> None:
    write_project_files(tmp_path, "app:api")
    script = ScriptDirectory.from_config(Config(str(tmp_path / "alembic.ini")))
    assert {"hotswap_0001", "jobs_0002", "mesh_0006"} <= set(script.get_heads())


def test_project_ini_lists_each_merged_versions_directory(tmp_path: Path) -> None:
    child_directory = tmp_path / "billing"
    child = _app(child_directory, migrations_directory=child_directory)
    child.name = "billing"
    target = migration_target(_app(tmp_path, merged_applications=(child,)))
    write_project_files(tmp_path, "app:api", target=target)
    text = (tmp_path / "alembic.ini").read_text(encoding="utf-8")
    assert "    %(here)s/billing/versions\n" in text


def test_project_ini_is_accepted_by_project_config(tmp_path: Path) -> None:
    write_project_files(tmp_path, "app:api")
    project_config(migration_target(_app(tmp_path)))


def test_alembic_revision_runs_the_environment(tmp_path: Path) -> None:
    # Without revision_environment, `alembic revision -m` skips env.py and its hook, and fails
    # on the framework heads.
    write_project_files(tmp_path, "app:api")
    target = migration_target(_app(tmp_path))
    assert project_config(target).get_main_option("revision_environment") == "true"
    no_ini = tmp_path / "in-code"
    no_ini.mkdir()
    assert (
        project_config(migration_target(_app(no_ini))).get_main_option("revision_environment")
        == "true"
    )


def test_env_py_names_the_application_spec(tmp_path: Path) -> None:
    write_project_files(tmp_path, "app:api")
    source = (tmp_path / "migrations" / "env.py").read_text(encoding="utf-8")
    ast.parse(source)
    assert 'load_application(config, "app:api")' in source


def test_project_files_refuse_existing_files(tmp_path: Path) -> None:
    (tmp_path / "alembic.ini").write_text("keep", encoding="utf-8")
    with pytest.raises(MigrationError) as raised:
        write_project_files(tmp_path, "app:api")
    assert raised.value.code == "migration_project_exists"
    assert raised.value.details["existing"] == [str(tmp_path / "alembic.ini")]
    assert not (tmp_path / "migrations").exists()


def test_import_root_of_a_package_target_is_the_parent_of_the_top_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "src" / "shadowpkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "app.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path / "src"))
    assert import_root(package, "shadowpkg.app:api") == "%(here)s/.."


def test_import_root_of_a_plain_module_is_here(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "plainmod_app.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert import_root(tmp_path, "plainmod_app:api") == "%(here)s"
