"""The env.py helpers of one migration target, below the runtime and the tooling.

Stackemic's packaged env.py calls them with the target that Stackemic passes in the Alembic config.
The helpers of ``stackemic.migrations`` call them with the target of an application.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from alembic.autogenerate import produce_migrations
from alembic.config import Config
from alembic.operations import ops as alembic_ops
from alembic.runtime.migration import MigrationContext
from alembic.util import CommandError, msg
from sqlalchemy import create_engine
from sqlalchemy import inspect as sqlalchemy_inspect
from sqlalchemy.engine import Connection

from .components import AUTOGENERATE_PLUGINS, include_object_excluding, render_item
from .connection import database_engine, migration_connection
from .errors import MigrationError
from .target import MigrationTarget


def target_options(target: MigrationTarget) -> dict[str, Any]:
    """The keyword arguments of context.configure for one migration target."""

    return {
        "include_object": include_object_excluding(target.child_tables()),
        "render_as_batch": True,
        "render_item": render_item,
        "compare_type": True,
        "autogenerate_plugins": list(AUTOGENERATE_PLUGINS),
        "process_revision_directives": revision_directives(target),
    }


@contextmanager
def target_connection(config: Config, target: MigrationTarget) -> Iterator[Connection]:
    """Yield the connection that Stackemic passed, or open the database of the target."""

    passed = config.attributes.get("connection")
    if passed is not None:
        yield passed
        return
    database = target.database
    if database is None:
        raise MigrationError(
            "migration_database_not_file",
            "The alembic command needs a file database; this application uses an in-memory database.",
        )
    database.parent.mkdir(parents=True, exist_ok=True)
    engine = database_engine(database)
    try:
        with migration_connection(engine) as connection:
            yield connection
    finally:
        engine.dispose()


def _application_heads(script: Any, versions: Path) -> list[str]:
    return sorted(
        head
        for head in script.get_heads()
        if Path(script.get_revision(head).path).resolve().parent == versions
    )


def _from_empty_schema(target: MigrationTarget) -> alembic_ops.MigrationScript:
    engine = create_engine("sqlite://")
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={
                    "include_object": include_object_excluding(target.child_tables()),
                    "compare_type": True,
                    "autogenerate_plugins": list(AUTOGENERATE_PLUGINS),
                },
            )
            return produce_migrations(context, target.metadata)
    finally:
        engine.dispose()


def revision_directives(target: MigrationTarget) -> Callable[[Any, Any, list[Any]], None]:
    """Alembic process_revision_directives hook of a Stackemic project (README rule R4)."""

    versions = target.versions_directory.resolve()

    def process(context: Any, revision: Any, directives: list[Any]) -> None:
        script = directives[0]
        heads = _application_heads(context.script, versions)
        if len(heads) > 1:
            raise CommandError(
                f"The application revisions end in {len(heads)} heads. Join them with: "
                f'alembic merge -m "merge" {" ".join(heads)}'
            )
        if script.head not in (None, "head"):
            # The alembic command line passes no head, the command function passes "head".
            return
        script.version_path = str(versions)
        if heads:
            script.head = heads[0]
            return
        script.head = "base"
        empty = _from_empty_schema(target)
        script.upgrade_ops = empty.upgrade_ops
        script.downgrade_ops = empty.downgrade_ops
        present = set(sqlalchemy_inspect(context.connection).get_table_names())
        if present & set(target.metadata.tables):
            msg(
                "This database already holds the application tables. After you commit this "
                "revision, record it once with: alembic stamp heads"
            )

    return process


__all__ = ["revision_directives", "target_connection", "target_options"]
