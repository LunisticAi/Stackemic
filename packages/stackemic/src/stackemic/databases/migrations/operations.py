"""Upgrade, revision, and model comparison on top of Alembic, run in-process."""

from __future__ import annotations

import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from alembic import command
from alembic.autogenerate import compare_metadata, produce_migrations
from alembic.operations import Operations
from alembic.operations import ops as alembic_ops
from alembic.runtime.migration import MigrationContext
from alembic.util import CommandError
from sqlalchemy import MetaData
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from .components import AUTOGENERATE_PLUGINS, include_object_excluding
from .config import project_config
from .connection import database_engine, migration_connection
from .errors import MigrationError
from .status import MigrationStatus, migration_status
from .target import MigrationTarget
from .version_rows import VersionRowMove, move_version_rows

_ADDITIVE_OPERATIONS = (
    alembic_ops.CreateTableOp,
    alembic_ops.CreateIndexOp,
    alembic_ops.AddColumnOp,
)


@dataclass(frozen=True)
class UpgradeResult:
    before: MigrationStatus
    after: MigrationStatus
    moved: VersionRowMove = VersionRowMove()

    @property
    def changed(self) -> bool:
        return self.moved.changed or self.before.to_dict() != self.after.to_dict()

    def to_dict(self) -> dict[str, Any]:
        return {
            "after": self.after.to_dict(),
            "before": self.before.to_dict(),
            "changed": self.changed,
            "moved": self.moved.to_dict(),
        }


def _invoke(operations: Operations, operation: alembic_ops.MigrateOperation) -> None:
    if isinstance(operation, alembic_ops.OpContainer):
        for child in operation.ops:
            _invoke(operations, child)
    elif isinstance(operation, _ADDITIVE_OPERATIONS):
        operations.invoke(operation)


def alembic_failure(error: BaseException) -> MigrationError:
    """Alembic's message plus one line that names the next command (README rule R5)."""

    text = f"{type(error).__name__}: {error}"
    hint = ""
    if "already exists" in text:
        hint = (
            "A development start built these tables from the models before the first revision. "
            "Record the revisions once with: alembic stamp heads. Or delete the development "
            "database with: stackemic migrate reset --app <module>:<attribute> --yes"
        )
    elif "Can't locate revision" in text:
        hint = (
            "The database records revisions that this project does not contain: a newer release "
            "upgraded it. Deploy that release again, or restore the backup taken before its upgrade."
        )
    return MigrationError(
        "migration_alembic_failed",
        f"Alembic failed: {text}" + (f"\n{hint}" if hint else ""),
        details={"error": text},
    )


def upgrade_database(target: MigrationTarget, connection: Connection, *, app: Any) -> UpgradeResult:
    """alembic upgrade heads on a prepared connection; the caller owns the transaction.

    The version tables of releases before the one alembic_version table move into alembic_version
    first, in the same transaction.
    """

    before = migration_status(target, connection)
    moved = move_version_rows(target, connection)
    try:
        command.upgrade(project_config(target, app=app, connection=connection), "heads")
    except (CommandError, SQLAlchemyError) as error:
        raise alembic_failure(error) from error
    return UpgradeResult(before, migration_status(target, connection), moved)


def build_from_metadata(
    metadata: MetaData, connection: Connection, *, exclude: Iterable[str] = ()
) -> None:
    """Add the missing tables, columns, and indexes of this metadata; read no project; record nothing."""

    context = MigrationContext.configure(
        connection,
        opts={
            "include_object": include_object_excluding(frozenset(exclude)),
            "compare_type": True,
            "autogenerate_plugins": list(AUTOGENERATE_PLUGINS),
        },
    )
    _invoke(Operations(context), produce_migrations(context, metadata).upgrade_ops)


def build_from_models(target: MigrationTarget, connection: Connection) -> None:
    """Add the missing tables, columns, and indexes of each history without revisions; record nothing."""

    for scope in target.scopes():
        if scope.has_application_revisions:
            continue
        build_from_metadata(scope.metadata, connection, exclude=scope.child_tables())


def prepare_database(target: MigrationTarget, connection: Connection, *, app: Any) -> UpgradeResult:
    """The development start: alembic upgrade heads, then the models of histories without revisions."""

    result = upgrade_database(target, connection, app=app)
    build_from_models(target, connection)
    return result


def model_differences(target: MigrationTarget, connection: Connection) -> tuple[Any, ...]:
    """What alembic check reports for each history with revisions, on this connection."""

    differences: list[Any] = []
    every = {name for scope in target.scopes() for name in scope.metadata.tables}
    for scope in target.scopes():
        if not scope.has_application_revisions:
            continue
        others = frozenset(every - set(scope.metadata.tables))
        context = MigrationContext.configure(
            connection,
            opts={
                "compare_type": True,
                "include_object": include_object_excluding(others),
                "autogenerate_plugins": list(AUTOGENERATE_PLUGINS),
            },
        )
        differences.extend(compare_metadata(context, scope.metadata))
    return tuple(differences)


@contextmanager
def _scratch_at_heads(target: MigrationTarget, *, app: Any) -> Iterator[Connection]:
    with tempfile.TemporaryDirectory() as scratch:
        engine = database_engine(Path(scratch) / "heads.sqlite3")
        try:
            with migration_connection(engine) as connection:
                upgrade_database(target, connection, app=app)
                yield connection
        finally:
            engine.dispose()


def create_revision(
    target: MigrationTarget, *, app: Any, message: str, autogenerate: bool = True
) -> Path:
    """alembic revision --autogenerate -m message, against a scratch database at heads."""

    with _scratch_at_heads(target, app=app) as connection:
        try:
            script = command.revision(
                project_config(target, app=app, connection=connection),
                message=message,
                autogenerate=autogenerate,
            )
        except CommandError as error:
            raise alembic_failure(error) from error
    if script is None or isinstance(script, list):
        raise alembic_failure(RuntimeError("Alembic wrote no revision file."))
    return Path(script.path)
