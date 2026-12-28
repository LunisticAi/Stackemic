"""Database-neutral schema inspection records and the integrity contract of a schema adapter."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from .capabilities import DatabaseCapabilities


@dataclass(frozen=True, order=True)
class DatabaseInspectionIssue:
    code: Literal["database_missing", "database_unavailable"]
    location: str
    details: str


@dataclass(frozen=True)
class SchemaInspection:
    """Why the database could not be inspected."""

    database_location: str | None = None
    database_issue: DatabaseInspectionIssue | None = None

    @property
    def is_current(self) -> bool:
        return self.database_issue is None


@dataclass(frozen=True)
class ForeignKeyViolation:
    table_name: str
    row_id: int | str | None
    parent_table: str
    foreign_key_index: int


@dataclass(frozen=True)
class IntegrityReport:
    foreign_key_violations: tuple[ForeignKeyViolation, ...]
    integrity_messages: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.foreign_key_violations and self.integrity_messages == ("ok",)


@runtime_checkable
class SchemaAdapter(Protocol):
    name: str
    capabilities: DatabaseCapabilities

    def check_integrity(self) -> IntegrityReport: ...


__all__ = [
    "DatabaseInspectionIssue",
    "ForeignKeyViolation",
    "IntegrityReport",
    "SchemaAdapter",
    "SchemaInspection",
]
