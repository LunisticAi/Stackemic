"""Write the standard Alembic files of a Stackemic project: alembic.ini and migrations/."""

from __future__ import annotations

import importlib.util
import os
import shutil
from pathlib import Path

from stackemic.databases.migrations import MigrationError, MigrationTarget
from stackemic.databases.migrations.config import ENVIRONMENT_DIRECTORY, ini_line

ALEMBIC_INI_TEMPLATE = """# Alembic configuration of this Stackemic project. Run the standard commands from this directory:
#   alembic upgrade heads
#   alembic revision --autogenerate -m "add a column"
#   alembic check

[alembic]
script_location = %(here)s/migrations
prepend_sys_path = {sys_path}
path_separator = newline
# Run env.py for every alembic revision, so that a revision without --autogenerate also goes on
# the application history.
revision_environment = true
# The revisions of this application, then the revisions of the Stackemic framework tables.
# A merged application that keeps its own revisions adds its versions directory here.
version_locations =
    %(here)s/migrations/versions
{merged_lines}    stackemic.databases.migrations:framework

[loggers]
keys = root,sqlalchemy,alembic

[handlers]
keys = console

[formatters]
keys = generic

[logger_root]
level = WARNING
handlers = console
qualname =

[logger_sqlalchemy]
level = WARNING
handlers =
qualname = sqlalchemy.engine

[logger_alembic]
level = INFO
handlers =
qualname = alembic

[handler_console]
class = StreamHandler
args = (sys.stderr,)
level = NOTSET
formatter = generic

[formatter_generic]
format = %(levelname)-5.5s [%(name)s] %(message)s
datefmt = %H:%M:%S
"""

ENV_PY_TEMPLATE = '''"""Alembic environment of this Stackemic project.

The alembic command imports the application below. A Stackemic start passes its own application
and an open connection in config.attributes, and does not reconfigure logging.
"""

from logging.config import fileConfig

from alembic import context

from stackemic.migrations import connect, load_application, stackemic_metadata, stackemic_options

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

app = load_application(config, "{app_spec}")
target_metadata = stackemic_metadata(app)

with connect(config, app) as connection:
    context.configure(
        connection=connection, target_metadata=target_metadata, **stackemic_options(app)
    )
    with context.begin_transaction():
        context.run_migrations()
'''


def import_root(project_root: Path, app_spec: str) -> str:
    """The prepend_sys_path value that makes the application of `app_spec` importable.

    It is the folder that holds the top package (or top module) of `app_spec`, so that a module
    inside the package never hides an installed package of the same name. The application must
    already be imported: the module spec is found on the current sys.path.
    """

    top = app_spec.split(":")[0].split(".")[0]
    spec = importlib.util.find_spec(top)
    if spec is None:
        return "%(here)s"
    if spec.submodule_search_locations:
        root = Path(next(iter(spec.submodule_search_locations))).resolve().parent
    elif spec.origin:
        root = Path(spec.origin).resolve().parent
    else:
        return "%(here)s"
    here = project_root.resolve()
    if root == here:
        return "%(here)s"
    return "%(here)s/" + os.path.relpath(root, here).replace(os.sep, "/")


def render_alembic_ini(
    app_spec: str, merged_lines: list[str] | None = None, *, sys_path: str = "%(here)s"
) -> str:
    """The text of alembic.ini; each merged line is one more version location."""

    lines = "".join(f"    {line}\n" for line in merged_lines or ())
    # str.replace, not str.format: the ini holds % and env.py holds braces.
    return (
        ALEMBIC_INI_TEMPLATE.replace("{merged_lines}", lines)
        .replace("{sys_path}", sys_path)
        .replace("{app_spec}", app_spec)
    )


def render_env_py(app_spec: str) -> str:
    """The text of migrations/env.py for the application at `app_spec`."""

    return ENV_PY_TEMPLATE.replace("{app_spec}", app_spec)


def scaffold_files(app_spec: str) -> dict[str, str]:
    """The Alembic files of a new project, as relative path -> content."""

    return {
        "alembic.ini": render_alembic_ini(app_spec),
        "migrations/env.py": render_env_py(app_spec),
        "migrations/script.py.mako": (ENVIRONMENT_DIRECTORY / "script.py.mako").read_text(
            encoding="utf-8"
        ),
        "migrations/versions/.gitkeep": "",
    }


def _paths(project_root: Path) -> tuple[Path, Path, Path, Path]:
    migrations = project_root / "migrations"
    return (
        project_root / "alembic.ini",
        migrations / "env.py",
        migrations / "script.py.mako",
        migrations / "versions",
    )


def write_project_files(
    project_root: Path, app_spec: str, *, target: MigrationTarget | None = None
) -> tuple[Path, ...]:
    """Write alembic.ini, migrations/env.py, migrations/script.py.mako, and migrations/versions/.

    Nothing is written when one of the three files exists. An existing migrations/versions
    directory keeps its revisions.
    """

    paths = _paths(project_root)
    existing = [path for path in paths[:3] if path.exists()]
    if existing:
        listed = ", ".join(str(path) for path in existing)
        raise MigrationError(
            "migration_project_exists",
            f"Stackemic writes the Alembic files only into a project that has none: {listed}",
            details={"existing": [str(path) for path in existing]},
        )
    merged = (
        [ini_line(target, scope.versions_directory.resolve()) for scope in target.scopes()[:-1]]
        if target is not None
        else []
    )
    ini_path, env_path, mako_path, versions = paths
    env_path.parent.mkdir(parents=True, exist_ok=True)
    versions.mkdir(parents=True, exist_ok=True)
    ini_path.write_text(
        render_alembic_ini(app_spec, merged, sys_path=import_root(project_root, app_spec)),
        encoding="utf-8",
    )
    env_path.write_text(render_env_py(app_spec), encoding="utf-8")
    shutil.copyfile(ENVIRONMENT_DIRECTORY / "script.py.mako", mako_path)
    return paths


__all__ = [
    "ALEMBIC_INI_TEMPLATE",
    "ENV_PY_TEMPLATE",
    "import_root",
    "render_alembic_ini",
    "render_env_py",
    "scaffold_files",
    "write_project_files",
]
