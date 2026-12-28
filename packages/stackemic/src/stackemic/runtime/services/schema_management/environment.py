"""The env.py helpers of a Stackemic application, re-exported by ``stackemic.migrations``.

They find the migration target of the application and call the target helpers of
``stackemic.databases.migrations.env_support``, which Stackemic's packaged env.py also uses.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from alembic.config import Config
from sqlalchemy import MetaData
from sqlalchemy.engine import Connection

from stackemic.databases.migrations.env_support import target_connection, target_options

from .target import migration_target


def stackemic_metadata(app: Any) -> MetaData:
    """The tables of this revision history: no framework table and no table of a merged history."""

    return migration_target(app).metadata


def stackemic_options(app: Any) -> dict[str, Any]:
    """The keyword arguments of context.configure for a Stackemic application."""

    return target_options(migration_target(app))


@contextmanager
def connect(config: Config, app: Any) -> Iterator[Connection]:
    """Yield the connection that Stackemic passed, or open the database of the application."""

    with target_connection(config, migration_target(app)) as connection:
        yield connection


__all__ = ["connect", "stackemic_metadata", "stackemic_options"]
