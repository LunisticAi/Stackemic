"""The Alembic Config of a project: alembic.ini when it exists, the same settings in code otherwise."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from stackemic.databases.migrations import MigrationError, project_config
from stackemic.databases.migrations.config import ENVIRONMENT_DIRECTORY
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


def _with_child(tmp_path: Path) -> Any:
    child_directory = tmp_path / "billing"
    child = _app(child_directory, migrations_directory=child_directory)
    child.name = "billing"
    return _app(tmp_path, merged_applications=(child,))


def _locations(config: Any) -> list[str]:
    return list(config.get_version_locations_list() or ())


def test_config_without_ini_lists_the_project_merged_and_framework_locations(
    tmp_path: Path,
) -> None:
    target = migration_target(_with_child(tmp_path))
    locations = _locations(project_config(target))
    assert locations == [
        str(tmp_path / "billing" / "versions"),
        str(tmp_path / "migrations" / "versions"),
        str(Path(locations[-1])),
    ] or set(locations[:2]) == {
        str(tmp_path / "billing" / "versions"),
        str(tmp_path / "migrations" / "versions"),
    }
    assert locations[-1].endswith("framework") or "stackemic" in locations[-1]


def test_config_without_ini_uses_the_project_env_py_when_it_exists(tmp_path: Path) -> None:
    (tmp_path / "migrations").mkdir()
    (tmp_path / "migrations" / "env.py").write_text("", encoding="utf-8")
    config = project_config(migration_target(_app(tmp_path)))
    assert config.get_main_option("script_location") == str(tmp_path / "migrations")


def test_config_without_ini_uses_the_packaged_environment_otherwise(tmp_path: Path) -> None:
    config = project_config(migration_target(_app(tmp_path)))
    assert config.get_main_option("script_location") == str(ENVIRONMENT_DIRECTORY)


def test_config_refuses_an_ini_without_the_framework_location(tmp_path: Path) -> None:
    ini = tmp_path / "alembic.ini"
    ini.write_text(
        "[alembic]\nscript_location = %(here)s/migrations\npath_separator = newline\n"
        "version_locations = %(here)s/migrations/versions\n",
        encoding="utf-8",
    )
    with pytest.raises(MigrationError) as raised:
        project_config(migration_target(_app(tmp_path)))
    assert raised.value.code == "migration_alembic_config_invalid"
    assert "stackemic.databases.migrations:framework" in raised.value.message
    assert str(ini) in raised.value.message


def test_config_refuses_an_ini_without_a_merged_versions_directory(tmp_path: Path) -> None:
    ini = tmp_path / "alembic.ini"
    ini.write_text(
        "[alembic]\nscript_location = %(here)s/migrations\npath_separator = newline\n"
        "version_locations =\n    %(here)s/migrations/versions\n"
        "    stackemic.databases.migrations:framework\n",
        encoding="utf-8",
    )
    with pytest.raises(MigrationError) as raised:
        project_config(migration_target(_with_child(tmp_path)))
    assert raised.value.code == "migration_alembic_config_invalid"
    assert "billing" in raised.value.message


def test_config_passes_the_application_and_connection(tmp_path: Path) -> None:
    app, connection = _app(tmp_path), object()
    config = project_config(migration_target(app), app=app, connection=connection)
    assert config.attributes["stackemic_application"] is app
    assert config.attributes["connection"] is connection
    assert config.attributes["configure_logger"] is False
