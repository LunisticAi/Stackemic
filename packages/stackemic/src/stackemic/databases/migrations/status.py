"""Read-only status of alembic_version against the revision scripts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection

from .config import project_config
from .errors import MigrationError
from .target import MigrationTarget


@dataclass(frozen=True)
class MigrationStatus:
    recorded: tuple[str, ...]  # sorted rows of alembic_version that the scripts contain
    heads: tuple[str, ...]  # sorted heads of the revision scripts
    unknown: tuple[str, ...]  # sorted rows of alembic_version that the scripts do not contain

    @property
    def is_current(self) -> bool:
        return not self.unknown and self.recorded == self.heads

    def to_dict(self) -> dict[str, Any]:
        return {
            "current": self.is_current,
            "heads": list(self.heads),
            "recorded": list(self.recorded),
            "unknown": list(self.unknown),
        }


def script_revisions(target: MigrationTarget) -> tuple[set[str], tuple[str, ...]]:
    """Every revision of the scripts and their sorted heads; it runs no env.py."""

    from .operations import alembic_failure

    config = project_config(target)
    try:
        script = ScriptDirectory.from_config(config)
        return {item.revision for item in script.walk_revisions()}, tuple(
            sorted(script.get_heads())
        )
    except MigrationError:
        raise
    except Exception as error:
        # A revision file that does not import, or a revision graph that Alembic refuses.
        raise alembic_failure(error) from error


def migration_status(target: MigrationTarget, connection: Connection) -> MigrationStatus:
    """Compare alembic_version with the revision scripts; it reads only and runs no env.py."""

    known, heads = script_revisions(target)
    recorded = set(MigrationContext.configure(connection).get_current_heads())
    return MigrationStatus(tuple(sorted(recorded & known)), heads, tuple(sorted(recorded - known)))
