"""Column types whose storage the connected database selects."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import String, Uuid
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator, TypeEngine


class UUIDType(TypeDecorator[uuid.UUID]):
    """``uuid.UUID`` values on every database.

    A database with a native UUID type stores that type, such as PostgreSQL. Another
    database, such as SQLite, stores the canonical text in ``VARCHAR(36)``.
    """

    impl = String
    cache_ok = True

    def __init__(self) -> None:
        super().__init__(length=36)

    def __repr__(self) -> str:
        return "UUIDType()"

    @property
    def python_type(self) -> type[uuid.UUID]:
        return uuid.UUID

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        if dialect.supports_native_uuid:
            return dialect.type_descriptor(Uuid())
        return dialect.type_descriptor(String(36))

    def process_bind_param(self, value: Any, dialect: Dialect) -> Any:
        if value is None:
            return None
        identity = value if isinstance(value, uuid.UUID) else uuid.UUID(value)
        return identity if dialect.supports_native_uuid else str(identity)

    def process_result_value(self, value: Any, dialect: Dialect) -> uuid.UUID | None:
        if value is None or isinstance(value, uuid.UUID):
            return value
        return uuid.UUID(value)


# Alembic writes the module of a column type in revision files, so it names the public module.
UUIDType.__module__ = "stackemic.schema"

__all__ = ["UUIDType"]
