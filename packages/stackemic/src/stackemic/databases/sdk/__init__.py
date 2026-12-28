"""Public SDK for implementing Stackemic database adapters."""

from .adapter import (
    DatabaseAdapter,
    DatabaseBuildResult,
    DatabaseContext,
    DatabaseReadiness,
)
from .capabilities import (
    ConstraintCapabilities,
    DatabaseCapabilities,
    IndexCapabilities,
)
from .errors import DatabaseError, SchemaOperationError
from .schema import (
    DatabaseInspectionIssue,
    ForeignKeyViolation,
    IntegrityReport,
    SchemaAdapter,
    SchemaInspection,
)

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
    "SchemaAdapter",
    "SchemaInspection",
    "SchemaOperationError",
]
