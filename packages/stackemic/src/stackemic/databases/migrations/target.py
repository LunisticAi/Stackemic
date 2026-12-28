"""What one migration acts on: a project, one SQLite database, and the applications that own its tables."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import MetaData, Table

from .components import RESERVED_TABLE_PREFIX
from .errors import MigrationError


@dataclass(frozen=True)
class MigrationTarget:
    """One revision history and the tables it owns.

    A merged application that declares `migrations=` keeps its revisions in its own versions
    directory; its heads are rows of the same `alembic_version` table.
    """

    project_root: Path
    # None is an in-memory database.
    database: Path | None
    metadata: MetaData
    # The directory that holds `versions/`; None means `<project_root>/migrations`.
    migrations_directory: Path | None = None
    name: str = "application"
    children: tuple[MigrationTarget, ...] = ()

    @property
    def versions_directory(self) -> Path:
        base = self.migrations_directory or self.project_root / "migrations"
        return base / "versions"

    @property
    def has_application_revisions(self) -> bool:
        directory = self.versions_directory
        return directory.is_dir() and any(
            path.suffix == ".py" and path.name != "__init__.py" for path in directory.iterdir()
        )

    def scopes(self) -> tuple[MigrationTarget, ...]:
        """Every revision history of the database: merged applications first, the root last.

        A table of the root can reference a table of a merged application, so the merged
        applications are brought up first.
        """

        return (*(scope for child in self.children for scope in child.scopes()), self)

    def child_tables(self) -> frozenset[str]:
        """The names of the tables that merged applications version; this history leaves them out."""

        return frozenset(
            name
            for child in self.children
            for scope in child.scopes()
            for name in scope.metadata.tables
        )


def application_metadata(tables: Iterable[Table], *, exclude: Iterable[str] = ()) -> MetaData:
    """Copy the application-owned tables into one MetaData; framework names are refused."""

    excluded = set(exclude)
    metadata = MetaData()
    for table in tables:
        if table.name.startswith(RESERVED_TABLE_PREFIX):
            raise MigrationError(
                "migration_reserved_table_name",
                f"Table '{table.name}' uses the prefix '{RESERVED_TABLE_PREFIX}' that Stackemic reserves.",
                details={"table": table.name},
            )
        if table.name not in metadata.tables and table.name not in excluded:
            table.to_metadata(metadata)
    return metadata
