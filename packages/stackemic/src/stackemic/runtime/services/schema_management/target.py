"""Build the migration target of a Stackemic instance: its database and tables."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from sqlalchemy import Table
from sqlalchemy.engine import make_url
from sqlalchemy.util import asbool

from stackemic.core.schema import collect_persisted_models
from stackemic.databases.migrations import MigrationTarget, application_metadata
from stackemic.databases.sqlite import split_sqlite_url


def collect_application_tables(instance: Any) -> list[Table]:
    """Return the tables that the application owns: its models and its plugin tables."""

    tables: list[Table] = []
    for model in collect_persisted_models(getattr(instance, "_stacks", ())):
        table = model if isinstance(model, Table) else getattr(model, "__table__", None)
        if table is not None:
            tables.append(table)
    plugin_manager = getattr(instance, "_plugin_manager", None)
    if plugin_manager is not None:
        tables.extend(item.table for item in plugin_manager.plugin_tables())
    return tables


def sqlite_database_path(instance: Any) -> Path | None:
    """Return the file of the SQLite database of the application; None for any other database."""

    return sqlite_database_file(
        getattr(instance, "database_url", None), getattr(instance, "project_root", None)
    )


def sqlite_database_file(database_url: Any, project_root: Any) -> Path | None:
    """Return the file that the SQLite adapter opens for `database_url`; None when in memory.

    A relative path is resolved against `project_root`, as the adapter resolves it.
    """

    if not database_url or project_root is None:
        return None
    parsed = make_url(str(database_url))
    database, _ = split_sqlite_url(str(database_url))
    if parsed.get_backend_name() != "sqlite" or database in {None, "", ":memory:"}:
        return None
    location = str(database)
    if asbool(parsed.query.get("uri", False)) and location.startswith("file:"):
        # An SQLite URI filename: the driver decodes %-escapes in its path and ignores the
        # path of an in-memory database.
        if parsed.query.get("mode") == "memory":
            return None
        location = unquote(location[len("file:") :])
        if location in {"", ":memory:"}:
            return None
    target = Path(location).expanduser()
    if not target.is_absolute():
        target = Path(project_root) / target
    return target.resolve()


@dataclass(frozen=True)
class ApplicationDatabase:
    """The database of one application of a process: a host or a preserve child of it."""

    instance: Any
    parents: tuple[str, ...]  # names of the applications below the host, this one last
    file: Path | None  # None when the database is in memory
    mount_path: str | None = None  # the path of the application below the host; None for the host

    @property
    def name(self) -> str:
        return str(self.instance.name)


def process_databases(instance: Any) -> tuple[ApplicationDatabase, ...]:
    """The database of the host and of each preserve child, at any depth.

    A child comes before the application that mounts it, so the host is last. A merged
    application has no entry: its tables are in the database of its root.
    """

    def visit(
        application: Any, parents: tuple[str, ...], path: str
    ) -> Iterator[ApplicationDatabase]:
        for child in tuple(getattr(application, "preserved_applications", ()) or ()):
            name = str(child.name)
            yield from visit(
                child, (*parents, name), f"{path}{application.apps[name].mount_path or ''}"
            )
        yield ApplicationDatabase(
            application, parents, sqlite_database_path(application), path or None
        )

    return tuple(visit(instance, (), ""))


def process_database_files(instance: Any) -> tuple[Path, ...]:
    """Every database file that the process of the host opens."""

    return tuple(item.file for item in process_databases(instance) if item.file is not None)


def require_separate_database_files(instance: Any) -> None:
    """Refuse two applications of one process on one file: each has its own alembic_version."""

    owners: dict[Path, str] = {}
    for item in process_databases(instance):
        if item.file is None:
            continue
        if item.file in owners:
            raise ValueError(
                f"Applications '{owners[item.file]}' and '{item.name}' use the same database "
                f"file '{item.file}'. An application in preserve mode needs its own database."
            )
        owners[item.file] = item.name


def _revision_owners(instance: Any) -> list[Any]:
    """The merged applications, at any depth, that keep their own revisions.

    A merged application keeps its own revisions when it declares `migrations=`. The tables of
    a merged application without it belong to the application that merges it, unless one of its
    own merged applications declares `migrations=`.
    """

    owners: list[Any] = []
    for child in tuple(getattr(instance, "merged_applications", ()) or ()):
        if getattr(child, "migrations_directory", None) is not None:
            owners.append(child)
        else:
            owners.extend(_revision_owners(child))
    return owners


def _history(instance: Any, *, database: Path | None, root: bool) -> MigrationTarget:
    children = tuple(
        _history(child, database=database, root=False) for child in _revision_owners(instance)
    )
    owned_elsewhere = {
        name for child in children for scope in child.scopes() for name in scope.metadata.tables
    }
    return MigrationTarget(
        project_root=Path(instance.project_root),
        database=database,
        metadata=application_metadata(
            collect_application_tables(instance), exclude=owned_elsewhere
        ),
        migrations_directory=getattr(instance, "migrations_directory", None),
        name="application" if root else str(instance.name),
        children=children,
    )


def migration_target(instance: Any) -> MigrationTarget:
    """Build the migration target from the configuration of the application only.

    The root history holds the tables of the application. Each merged application that declares
    `migrations=` is a history of its own, with its own revisions; its heads are rows of the same
    `alembic_version` table.
    """

    return _history(instance, database=sqlite_database_path(instance), root=True)


__all__ = [
    "ApplicationDatabase",
    "collect_application_tables",
    "migration_target",
    "process_database_files",
    "process_databases",
    "require_separate_database_files",
    "sqlite_database_file",
    "sqlite_database_path",
]
