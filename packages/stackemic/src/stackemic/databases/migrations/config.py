"""The Alembic Config of a Stackemic project: its alembic.ini, or the same settings in code."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.util.pyfiles import coerce_resource_to_filename

from .components import FRAMEWORK_VERSION_LOCATION
from .errors import MigrationError
from .target import MigrationTarget

ENVIRONMENT_DIRECTORY = Path(__file__).with_name("environment")
# The keys under which Stackemic passes its application and its migration target to env.py.
APPLICATION_ATTRIBUTE = "stackemic_application"
TARGET_ATTRIBUTE = "stackemic_migration_target"


def _option(path: Path) -> str:
    # Config values go through ConfigParser interpolation, which treats % as special.
    return str(path).replace("%", "%%")


def _framework_directory() -> Path:
    return Path(str(coerce_resource_to_filename(FRAMEWORK_VERSION_LOCATION))).resolve()


def required_version_locations(target: MigrationTarget) -> tuple[Path, ...]:
    """The project versions directory, each merged versions directory, and the framework revisions."""

    merged = tuple(scope.versions_directory for scope in target.scopes()[:-1])
    return (
        *(path.resolve() for path in (target.versions_directory, *merged)),
        _framework_directory(),
    )


def ini_line(target: MigrationTarget, path: Path) -> str:
    """The version_locations line of alembic.ini for one required directory."""

    if path == _framework_directory():
        return FRAMEWORK_VERSION_LOCATION
    try:
        return "%(here)s/" + path.relative_to(target.project_root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _in_code(target: MigrationTarget) -> Config:
    config = Config()
    project_env = target.project_root / "migrations" / "env.py"
    location = project_env.parent if project_env.is_file() else ENVIRONMENT_DIRECTORY
    config.set_main_option("script_location", _option(location))
    config.set_main_option("path_separator", "newline")
    config.set_main_option("revision_environment", "true")
    config.set_main_option(
        "version_locations",
        "\n".join(_option(path) for path in required_version_locations(target)),
    )
    return config


def _from_ini(target: MigrationTarget, ini: Path) -> Config:
    config = Config(str(ini))
    listed = {
        coerce_resource_to_filename(item).resolve()
        for item in config.get_version_locations_list() or ()
    }
    missing = [path for path in required_version_locations(target) if path not in listed]
    if missing:
        lines = "\n".join(f"    {ini_line(target, path)}" for path in missing)
        raise MigrationError(
            "migration_alembic_config_invalid",
            f"{ini} does not list every revision directory of this application. "
            f"Add these lines under version_locations:\n{lines}",
            details={"alembic_ini": str(ini), "missing": [str(path) for path in missing]},
        )
    return config


def project_config(target: MigrationTarget, *, app: Any = None, connection: Any = None) -> Config:
    """The Alembic Config of the project; Stackemic passes its application and connection."""

    ini = target.project_root / "alembic.ini"
    config = _from_ini(target, ini) if ini.is_file() else _in_code(target)
    config.attributes["configure_logger"] = False
    config.attributes[TARGET_ATTRIBUTE] = target
    if app is not None:
        config.attributes[APPLICATION_ATTRIBUTE] = app
    if connection is not None:
        config.attributes["connection"] = connection
    return config
