"""Resolved Python annotation normalization and model field extraction."""

from __future__ import annotations

import collections.abc
import inspect
import types
from typing import Annotated, Any, ForwardRef, Literal, Union, get_args, get_origin

from .common import (
    CanonicalAnnotation,
    _canonical_literal_value,
    _canonical_union,
    _is_request_optional_extension,
    _normalize_name,
    _runtime_name,
    unwrap_field_annotation,
)
from .source import canonical_source_annotation


def canonical_runtime_annotation(annotation: Any) -> CanonicalAnnotation:
    """Normalize one resolved Python annotation to its value-type shape."""
    if isinstance(annotation, str):
        return canonical_source_annotation(annotation)
    if isinstance(annotation, ForwardRef):
        return canonical_source_annotation(annotation.__forward_arg__)
    if annotation is Any:
        return CanonicalAnnotation("any")
    if annotation is None or annotation is type(None):
        return CanonicalAnnotation("none")
    if annotation is Ellipsis:
        return CanonicalAnnotation("ellipsis")

    unwrapped = unwrap_field_annotation(annotation)
    if unwrapped is not annotation:
        return canonical_runtime_annotation(unwrapped)

    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Annotated:
        return canonical_runtime_annotation(args[0]) if args else CanonicalAnnotation("any")
    if origin in (Union, types.UnionType):
        return _canonical_union(canonical_runtime_annotation(arg) for arg in args)
    if origin is Literal:
        return CanonicalAnnotation(
            "generic",
            "Literal",
            tuple(_canonical_literal_value(arg) for arg in args),
        )
    if origin is collections.abc.Callable:
        parameters = args[0] if args else Ellipsis
        return_annotation = args[1] if len(args) > 1 else Any
        return CanonicalAnnotation(
            "generic",
            "Callable",
            (
                _canonical_runtime_callable_parameters(parameters),
                canonical_runtime_annotation(return_annotation),
            ),
        )
    if origin is not None:
        return CanonicalAnnotation(
            "generic",
            _runtime_name(origin),
            tuple(canonical_runtime_annotation(arg) for arg in args),
        )

    if isinstance(annotation, type):
        return CanonicalAnnotation("name", _runtime_name(annotation))
    raw_name = str(getattr(annotation, "__name__", "") or "")
    if raw_name:
        return CanonicalAnnotation("name", _normalize_name(raw_name))
    return canonical_source_annotation(str(annotation))


def annotations_equivalent(expected: Any, authored: Any) -> bool:
    """Return whether two runtime/source annotations express the same value type."""
    return canonical_runtime_annotation(expected) == canonical_runtime_annotation(authored)


def field_request_annotation_compatible(
    expected: Any,
    authored: Any,
    *,
    default: Any = inspect.Parameter.empty,
) -> bool:
    """Accept an exact field type or a default-None request-only optional extension."""
    expected_shape = canonical_runtime_annotation(expected)
    authored_shape = canonical_runtime_annotation(authored)
    return expected_shape == authored_shape or (
        default is None and _is_request_optional_extension(expected_shape, authored_shape)
    )


def render_annotation(annotation: Any) -> str:
    """Render a stable, wrapper-free value annotation."""
    return canonical_runtime_annotation(annotation).render()


def _canonical_runtime_callable_parameters(value: Any) -> CanonicalAnnotation:
    if value is Ellipsis:
        return CanonicalAnnotation("ellipsis")
    if isinstance(value, (list, tuple)):
        return CanonicalAnnotation(
            "parameters",
            args=tuple(canonical_runtime_annotation(item) for item in value),
        )
    return canonical_runtime_annotation(value)
