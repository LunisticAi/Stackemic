"""Normalized database errors exposed by database adapters."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DatabaseError:
    code: str
    message: str
    constraint: str | None = None


class SchemaOperationError(RuntimeError):
    """Raised when a schema operation cannot be performed safely."""


__all__ = ["DatabaseError", "SchemaOperationError"]
