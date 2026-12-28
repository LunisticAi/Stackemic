"""The SQLite connection recipe of every migration write."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import URL, create_engine
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.pool import NullPool

from .errors import MigrationError

# A migration may wait for another writer, for example a second process upgrading the same
# database. It must see that result instead of failing on a short busy timeout.
MIGRATION_BUSY_TIMEOUT_MS = 60_000


def database_engine(database: Path) -> Engine:
    """Return an engine for one SQLite file; the URL is built so that `#`, `?` and `%` stay literal."""

    return create_engine(
        URL.create("sqlite", database=str(database)),
        poolclass=NullPool,
        hide_parameters=True,
    )


def _violations(connection: Connection) -> set[tuple[Any, ...]]:
    return {tuple(row) for row in connection.exec_driver_sql("PRAGMA foreign_key_check").all()}


@contextmanager
def migration_connection(engine: Engine) -> Iterator[Connection]:
    """Yield a connection inside one BEGIN IMMEDIATE transaction prepared for schema changes.

    SQLite ignores PRAGMA foreign_keys inside a transaction, so it is switched off before BEGIN:
    Alembic batch mode drops and recreates tables, and with foreign keys on, dropping a parent
    table would delete child rows. Legacy renames keep SQLite from rewriting views and foreign
    keys of other tables when a table is renamed. Commit fails on a foreign-key violation that
    this transaction introduced; violations that existed before stay with their owner.
    """

    with engine.connect() as connection:
        settings = {
            name: int(connection.exec_driver_sql(f"PRAGMA {name}").scalar_one())
            for name in ("foreign_keys", "legacy_alter_table", "busy_timeout")
        }
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
        connection.exec_driver_sql("PRAGMA legacy_alter_table=ON")
        connection.exec_driver_sql(
            f"PRAGMA busy_timeout={max(settings['busy_timeout'], MIGRATION_BUSY_TIMEOUT_MS)}"
        )
        try:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                existing = _violations(connection)
                yield connection
                introduced = _violations(connection) - existing
                if introduced:
                    raise MigrationError(
                        "migration_foreign_key_violation",
                        "The migration left foreign-key violations.",
                        details={
                            "violations": [list(item) for item in sorted(introduced, key=repr)]
                        },
                    )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        finally:
            for name, value in settings.items():
                connection.exec_driver_sql(f"PRAGMA {name}={value}")
