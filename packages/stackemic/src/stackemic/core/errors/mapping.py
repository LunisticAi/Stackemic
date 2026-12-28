"""Transport-neutral application exception normalization."""

from __future__ import annotations

import traceback
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from sqlalchemy.exc import StatementError

from stackemic.core.contracts.config import RouteSpec

from .contracts import (
    DatabaseErrorMapper,
    ErrorMapper,
    ErrorMappings,
    NormalizedErrorMappings,
)
from .types import StackemicError, ValidationError


@dataclass(frozen=True)
class MappedException:
    """Canonical error plus internal observability metadata."""

    error: StackemicError
    failure_code: str
    log_exception: Exception


class WorkerHandlerFailure(Exception):
    """A handler failure that a worker already mapped, with the text of its traceback."""

    def __init__(self, error: StackemicError, failure_code: str, traceback_text: str) -> None:
        super().__init__(traceback_text)
        self.mapped = MappedException(error=error, failure_code=failure_code, log_exception=self)


def normalize_exception(
    exc: Exception,
    route_spec: RouteSpec,
    error_mappings: NormalizedErrorMappings,
    error_mapper: ErrorMapper | None,
    *,
    database_error_mapper: DatabaseErrorMapper | None = None,
    cancellation_failure: StackemicError | None = None,
) -> MappedException:
    """Normalize one exception through the configured application surfaces.

    ``cancellation_failure`` replaces the unhandled fallback only: an exception
    that no application surface classifies after a deadline or stop request
    reports that cancellation.
    """

    if isinstance(exc, WorkerHandlerFailure):
        return exc.mapped

    if isinstance(exc, StackemicError):
        return MappedException(
            error=exc,
            failure_code=str(exc.code or "stackemic_error"),
            log_exception=exc,
        )

    # The type of an enum column refuses the value before the database sees it. The exact type
    # leaves out the KeyError or IndexError of a custom column type.
    if isinstance(exc, StatementError) and type(exc.orig) is LookupError:
        return MappedException(
            error=ValidationError(str(exc.orig), code="invalid_enum_value"),
            failure_code="invalid_enum_value",
            log_exception=exc,
        )

    if database_error_mapper is not None:
        try:
            database_error = database_error_mapper(exc)
            if database_error is not None and not isinstance(database_error, StackemicError):
                raise TypeError(
                    "database_error_mapper must return StackemicError or None, "
                    f"got {type(database_error).__name__}"
                )
        except Exception as mapping_error:
            return _mapping_failure(mapping_error, code="database_error_mapping_failed")
        if database_error is not None:
            return MappedException(
                error=database_error,
                failure_code=str(database_error.code or "database_error"),
                log_exception=exc,
            )

    status = _resolve_declarative_status(exc, error_mappings)
    if status is not None:
        try:
            error = _declarative_error(exc, status)
        except Exception as mapping_error:
            return _mapping_failure(mapping_error, code="error_mapping_failed")
        return MappedException(
            error=error,
            failure_code=error.code,
            log_exception=exc,
        )

    if error_mapper is not None:
        try:
            mapped = error_mapper(exc, route_spec)
            if mapped is not None and not isinstance(mapped, StackemicError):
                raise TypeError(
                    f"error_mapper must return StackemicError or None, got {type(mapped).__name__}"
                )
        except Exception as mapper_error:
            return _mapping_failure(mapper_error, code="error_mapper_failed")
        if mapped is not None:
            return MappedException(
                error=mapped,
                failure_code=str(mapped.code or "mapped_error"),
                log_exception=exc,
            )

    if cancellation_failure is not None:
        return MappedException(
            error=cancellation_failure,
            failure_code=str(cancellation_failure.code or "stackemic_error"),
            log_exception=exc,
        )

    return MappedException(
        error=StackemicError(
            str(exc),
            details={"traceback": _traceback_lines(exc)},
        ),
        failure_code="unhandled_exception",
        log_exception=exc,
    )


def normalize_error_mappings(
    error_mappings: ErrorMappings | None,
) -> NormalizedErrorMappings:
    """Validate and freeze declarative error mappings during composition."""

    if error_mappings is None:
        return MappingProxyType({})
    if not isinstance(error_mappings, Mapping):
        raise TypeError("error_mappings must be a mapping")

    normalized: dict[type[Exception], int] = {}
    for exception_type, definition in error_mappings.items():
        if not isinstance(exception_type, type) or not issubclass(exception_type, Exception):
            raise TypeError("error_mappings keys must be Exception classes")
        if issubclass(exception_type, StackemicError):
            raise ValueError(
                "error_mappings cannot register StackemicError subclasses; raise them directly"
            )
        if not isinstance(definition, Mapping):
            raise TypeError(f"error_mappings[{exception_type.__name__}] must be a mapping")
        if set(definition) != {"status"}:
            raise ValueError(
                f"error_mappings[{exception_type.__name__}] must contain exactly 'status'"
            )
        status = definition["status"]
        if isinstance(status, bool) or not isinstance(status, int):
            raise TypeError(
                f"error_mappings[{exception_type.__name__}]['status'] must be an integer"
            )
        if not 400 <= status <= 599:
            raise ValueError(
                f"error_mappings[{exception_type.__name__}]['status'] must be between 400 and 599"
            )
        normalized[exception_type] = status
    return MappingProxyType(normalized)


def _resolve_declarative_status(
    exc: Exception,
    error_mappings: NormalizedErrorMappings,
) -> int | None:
    for exception_type in type(exc).__mro__:
        status = error_mappings.get(exception_type)
        if status is not None:
            return status
    return None


def _declarative_error(exc: Exception, status: int) -> StackemicError:
    raw_message = getattr(exc, "message", None)
    message = str(exc) if raw_message is None else raw_message
    if not isinstance(message, str):
        raise TypeError("registered exception message must be a string")

    code = getattr(exc, "code", None)
    if not isinstance(code, str) or not code:
        raise TypeError("registered exception code must be a non-empty string")

    details: Any = getattr(exc, "details", {})
    if not isinstance(details, Mapping):
        raise TypeError("registered exception details must be a mapping")

    return StackemicError(
        message,
        status=status,
        code=code,
        details=dict(details),
    )


def _mapping_failure(exc: Exception, *, code: str) -> MappedException:
    return MappedException(
        error=StackemicError(
            "Application error mapping failed",
            status=500,
            code=code,
            details={"traceback": _traceback_lines(exc)},
        ),
        failure_code=code,
        log_exception=exc,
    )


def _traceback_lines(exc: BaseException) -> list[str]:
    return traceback.format_exception(type(exc), exc, exc.__traceback__)


__all__ = [
    "MappedException",
    "WorkerHandlerFailure",
    "normalize_error_mappings",
    "normalize_exception",
]
