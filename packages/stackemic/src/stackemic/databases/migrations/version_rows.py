"""Move the version tables of releases before the one alembic_version table into alembic_version.

Those releases recorded the framework heads in _stackemic_framework_version, the heads of each
merged application in _stackemic_version_<name>, and the histories built from models in
_stackemic_model_schema. The move copies the recorded revisions into alembic_version and drops
those tables, in the transaction of the upgrade. Alembic accepts only heads in alembic_version, so
the move keeps the newest recorded revision of each branch: a row that is an ancestor of another
recorded row, in either table, is not kept. Afterwards alembic_version and the revision files are
the only schema state, and plain alembic works on the database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from alembic.script import ScriptDirectory
from sqlalchemy import inspect
from sqlalchemy.engine import Connection

from .components import VERSION_TABLE
from .config import project_config
from .errors import MigrationError
from .status import script_revisions
from .target import MigrationTarget

FRAMEWORK_VERSION_TABLE = "_stackemic_framework_version"
MERGED_VERSION_TABLE_PREFIX = "_stackemic_version_"
MODEL_SCHEMA_TABLE = "_stackemic_model_schema"
# Framework revisions that no release contains any more; their rows are dropped, not moved.
RETIRED_FRAMEWORK_REVISIONS = frozenset({"core_0001"})

_PLAIN_NAME = re.compile(r"^[A-Za-z0-9_]+$")


@dataclass(frozen=True)
class VersionRowMove:
    revisions: tuple[str, ...] = ()  # sorted revisions inserted into alembic_version
    removed: tuple[str, ...] = ()  # sorted rows deleted from alembic_version: ancestors, retired
    retired: tuple[str, ...] = ()  # sorted rows of retired framework revisions, dropped
    tables: tuple[str, ...] = ()  # sorted old tables, dropped
    statements: tuple[str, ...] = ()  # the SQL that ran, in order

    @property
    def changed(self) -> bool:
        return bool(self.statements)

    def to_dict(self) -> dict[str, Any]:
        return {
            "removed": list(self.removed),
            "retired": list(self.retired),
            "revisions": list(self.revisions),
            "statements": list(self.statements),
            "tables": list(self.tables),
        }


def _name(table: str) -> str:
    return table if _PLAIN_NAME.match(table) else '"' + table.replace('"', '""') + '"'


def _literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _newest_revisions(target: MigrationTarget, revisions: set[str], known: set[str]) -> set[str]:
    """The revisions that are not an ancestor of another one; a revision of no script stays."""

    script = ScriptDirectory.from_config(project_config(target))
    ancestors: set[str] = set()
    for revision in revisions & known:
        ancestors.update(
            item.revision
            for item in script.iterate_revisions(revision, "base")
            if item.revision != revision
        )
    return revisions - ancestors


def old_version_tables(connection: Connection) -> tuple[str, ...]:
    """The sorted old Stackemic version tables of this database."""

    names = connection.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
    ).scalars()
    return tuple(
        sorted(
            str(name)
            for name in names
            if name in {FRAMEWORK_VERSION_TABLE, MODEL_SCHEMA_TABLE}
            or str(name).startswith(MERGED_VERSION_TABLE_PREFIX)
        )
    )


def move_version_rows(target: MigrationTarget, connection: Connection) -> VersionRowMove:
    """Copy the rows of the old version tables into alembic_version, then drop those tables.

    alembic_version then holds the heads of every recorded revision: the move inserts the heads
    that it lacks and deletes the rows that are ancestors of a head or retired revisions. The
    caller owns the transaction. A row that no revision script contains and that is not a
    retired framework revision stops the move before any write.
    """

    tables = old_version_tables(connection)
    if not tables:
        return VersionRowMove()
    known, _heads = script_revisions(target)
    rows: set[str] = set()
    for table in tables:
        if table == MODEL_SCHEMA_TABLE:
            continue
        recorded = {
            str(value)
            for value in connection.exec_driver_sql(
                f"SELECT version_num FROM {_name(table)}"
            ).scalars()
        }
        unknown = sorted(recorded - known - RETIRED_FRAMEWORK_REVISIONS)
        if unknown:
            raise MigrationError(
                "migration_revision_unknown",
                f"{table} records revisions that this release does not contain: "
                f"{', '.join(unknown)}. A newer release upgraded this database. Deploy that "
                "release again, or restore the backup taken before its upgrade.",
                details={"table": table, "unknown": unknown},
            )
        rows |= recorded
    statements: list[str] = []
    if not inspect(connection).has_table(VERSION_TABLE):
        # The table that Alembic creates, so that plain alembic reads the moved rows.
        statements.append(
            f"CREATE TABLE {VERSION_TABLE} (version_num VARCHAR(32) NOT NULL, "
            "CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
        )
        present: set[str] = set()
    else:
        present = {
            str(value)
            for value in connection.exec_driver_sql(
                f"SELECT version_num FROM {VERSION_TABLE}"
            ).scalars()
        }
    heads = _newest_revisions(target, (rows | present) - RETIRED_FRAMEWORK_REVISIONS, known)
    removed = tuple(sorted(present - heads))
    moved = tuple(sorted(heads - present))
    statements.extend(
        f"DELETE FROM {VERSION_TABLE} WHERE version_num = {_literal(revision)}"
        for revision in removed
    )
    statements.extend(
        f"INSERT INTO {VERSION_TABLE} (version_num) VALUES ({_literal(revision)})"
        for revision in moved
    )
    statements.extend(f"DROP TABLE {_name(table)}" for table in tables)
    for statement in statements:
        connection.exec_driver_sql(statement)
    return VersionRowMove(
        revisions=moved,
        removed=removed,
        retired=tuple(sorted((rows | present) & RETIRED_FRAMEWORK_REVISIONS)),
        tables=tables,
        statements=tuple(statements),
    )


__all__ = [
    "VersionRowMove",
    "move_version_rows",
    "old_version_tables",
]
