"""SQLite implementation of Stackemic's schema adapter contract: integrity checks only."""

from __future__ import annotations

from typing import Any

from .sdk import DatabaseCapabilities, ForeignKeyViolation, IntegrityReport


class SQLiteSchemaAdapter:
    """Report the integrity of a SQLite database. Alembic revisions write every schema."""

    name = "sqlite"

    def __init__(self, engine: Any, capabilities: DatabaseCapabilities) -> None:
        self.engine = engine
        self.capabilities = capabilities

    def check_integrity(self) -> IntegrityReport:
        with self.engine.connect() as connection:
            foreign_key_rows = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
            integrity_rows = connection.exec_driver_sql("PRAGMA integrity_check").fetchall()
        violations = tuple(
            ForeignKeyViolation(
                table_name=str(row[0]),
                row_id=row[1],
                parent_table=str(row[2]),
                foreign_key_index=int(row[3]),
            )
            for row in foreign_key_rows
        )
        messages = tuple(str(row[0]) for row in integrity_rows)
        return IntegrityReport(
            foreign_key_violations=violations,
            integrity_messages=messages,
        )


__all__ = ["SQLiteSchemaAdapter"]
