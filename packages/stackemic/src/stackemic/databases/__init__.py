"""Stackemic database adapter surface."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .._lazy_exports import lazy_exports

if TYPE_CHECKING:
    from .sdk import (
        ConstraintCapabilities,
        DatabaseAdapter,
        DatabaseBuildResult,
        DatabaseCapabilities,
        DatabaseContext,
        DatabaseError,
        DatabaseInspectionIssue,
        DatabaseReadiness,
        ForeignKeyViolation,
        IndexCapabilities,
        IntegrityReport,
        SchemaAdapter,
        SchemaInspection,
        SchemaOperationError,
    )
    from .sqlite import SQLite

_EXPORTS = {
    "ConstraintCapabilities": ".sdk:ConstraintCapabilities",
    "DatabaseAdapter": ".sdk:DatabaseAdapter",
    "DatabaseBuildResult": ".sdk:DatabaseBuildResult",
    "DatabaseCapabilities": ".sdk:DatabaseCapabilities",
    "DatabaseContext": ".sdk:DatabaseContext",
    "DatabaseError": ".sdk:DatabaseError",
    "DatabaseInspectionIssue": ".sdk:DatabaseInspectionIssue",
    "DatabaseReadiness": ".sdk:DatabaseReadiness",
    "ForeignKeyViolation": ".sdk:ForeignKeyViolation",
    "IndexCapabilities": ".sdk:IndexCapabilities",
    "IntegrityReport": ".sdk:IntegrityReport",
    "SchemaAdapter": ".sdk:SchemaAdapter",
    "SchemaInspection": ".sdk:SchemaInspection",
    "SchemaOperationError": ".sdk:SchemaOperationError",
    "SQLite": ".sqlite:SQLite",
}

__all__ = [
    "ConstraintCapabilities",
    "DatabaseAdapter",
    "DatabaseBuildResult",
    "DatabaseCapabilities",
    "DatabaseContext",
    "DatabaseError",
    "DatabaseInspectionIssue",
    "DatabaseReadiness",
    "ForeignKeyViolation",
    "IndexCapabilities",
    "IntegrityReport",
    "SQLite",
    "SchemaAdapter",
    "SchemaInspection",
    "SchemaOperationError",
]

__getattr__, __dir__ = lazy_exports(__name__, _EXPORTS)
