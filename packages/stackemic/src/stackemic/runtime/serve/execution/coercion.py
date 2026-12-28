"""Transport-neutral typed-value coercion for runtime execution."""

from __future__ import annotations

from functools import lru_cache
from types import UnionType
from typing import Annotated, Any, List, Union, get_args, get_origin

from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from pydantic.errors import PydanticSchemaGenerationError, PydanticUserError

from stackemic.core.contracts.typing import (
    AnnotationResolutionError,
    require_resolved_request_annotation,
)
from stackemic.core.errors import ValidationError
from stackemic.core.errors.validation import validation_error_details


def _prepare_value(
    value: Any,
    annotation: Any,
    *,
    query_value: bool,
) -> Any:
    """Shape a value for its annotation before validation.

    A query string carries one occurrence of a key as a scalar and several
    occurrences as a list, so ``query_value`` lets the annotation decide:
    a collection receives a list, and a scalar receives the last value.
    """
    origin = get_origin(annotation)
    args = get_args(annotation)

    if origin is Annotated and args:
        return _prepare_value(
            value,
            args[0],
            query_value=query_value,
        )

    if origin in (Union, UnionType) and args:
        non_none = [arg for arg in args if arg is not type(None)]
        if len(non_none) == 1:
            return _prepare_value(
                value,
                non_none[0],
                query_value=query_value,
            )

    if origin in (list, List, tuple, set, frozenset):
        if query_value and not isinstance(value, (list, tuple, set, frozenset)):
            return [value]
        return value

    if query_value and isinstance(value, list):
        if not value:
            return value
        return value[-1]

    return value


@lru_cache(maxsize=512)
def _type_adapter(annotation: Any) -> TypeAdapter[Any]:
    return TypeAdapter(annotation)


def _validator_for(annotation: Any) -> TypeAdapter[Any]:
    """Build each annotation's validator once; unhashable annotations are not cached."""

    try:
        return _type_adapter(annotation)
    except TypeError:
        return TypeAdapter(annotation)


def coerce_typed_value(
    value: Any,
    type_spec: Any,
    *,
    field_name: str | None = None,
    query_value: bool = False,
) -> Any:
    try:
        annotation = require_resolved_request_annotation(
            type_spec,
            parameter_name=field_name,
        )
    except AnnotationResolutionError as exc:
        field_label = f" for '{field_name}'" if field_name else ""
        raise ValidationError(
            f"Unsupported request annotation{field_label}.",
            code="unsupported_request_annotation",
            details={
                "field": field_name,
                "annotation": repr(type_spec),
            },
        ) from exc

    prepared = _prepare_value(
        value,
        annotation,
        query_value=query_value,
    )
    try:
        return _validator_for(annotation).validate_python(prepared)
    except PydanticValidationError as exc:
        field_label = f" for '{field_name}'" if field_name else ""
        raise ValidationError(
            f"Request validation failed{field_label}.",
            code="request_validation_failed",
            errors=validation_error_details(exc, field_name=field_name),
        ) from exc
    except (
        PydanticSchemaGenerationError,
        PydanticUserError,
        TypeError,
    ) as exc:
        field_label = f" for '{field_name}'" if field_name else ""
        raise ValidationError(
            f"Unsupported request annotation{field_label}.",
            code="unsupported_request_annotation",
            details={
                "field": field_name,
                "annotation": repr(annotation),
            },
        ) from exc


__all__ = ["coerce_typed_value"]
