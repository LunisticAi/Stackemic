"""Application error-mapping contracts shared by composition and execution."""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable, Mapping, TypedDict

from .types import StackemicError

if TYPE_CHECKING:
    from stackemic.core.contracts.config import RouteSpec


ErrorMapper = Callable[[Exception, "RouteSpec"], StackemicError | None]
DatabaseErrorMapper = Callable[[Exception], StackemicError | None]


class ErrorMapping(TypedDict):
    """Declarative HTTP classification for a trusted exception class."""

    status: int


ErrorMappings = Mapping[type[Exception], ErrorMapping]
NormalizedErrorMappings = Mapping[type[Exception], int]


__all__ = [
    "ErrorMapping",
    "ErrorMappings",
    "ErrorMapper",
    "DatabaseErrorMapper",
    "NormalizedErrorMappings",
]
