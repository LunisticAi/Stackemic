"""
Canonical SQLAlchemy declaration surface for Stackemic examples/docs.

Importing from here gives a stable, project-authored facade for common SQLAlchemy
declaration utilities used in model definitions and route examples.
"""

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    MetaData,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import (
    Mapped,
    mapped_column,
    relationship,
)

from stackemic.core.models.column_types import UUIDType

__all__ = [
    "BigInteger",
    "Boolean",
    "CheckConstraint",
    "Column",
    "Date",
    "DateTime",
    "Enum",
    "Float",
    "ForeignKey",
    "ForeignKeyConstraint",
    "Integer",
    "JSON",
    "Mapped",
    "MetaData",
    "PrimaryKeyConstraint",
    "SmallInteger",
    "String",
    "Text",
    "UUIDType",
    "UniqueConstraint",
    "func",
    "mapped_column",
    "relationship",
]
