"""Method kinds of authored model and Stack methods, as the analyzer reads them from source."""

from __future__ import annotations

from typing import Literal

from .source_types import SourceDecorator, SourceMethod

MethodKind = Literal["http", "private", "watch", "job", "network"]

HTTP_DECORATORS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"})
ROOT_VERBS = frozenset({"get", "post", "put", "patch", "delete"})
KIND_DECORATORS: dict[str, MethodKind] = {"watch": "watch", "job": "job", "network": "network"}
PLAIN_PYTHON_DECORATORS = frozenset(
    {"staticmethod", "classmethod", "property", "setter", "getter", "deleter", "cached_property"}
)


def method_kind(method: SourceMethod) -> MethodKind | None:
    """The kind of ``method``, or ``None`` when it is not a Stackemic method.

    A name that starts with ``_`` has no kind. A Stackemic decorator decides the kind. Without
    one, a ``staticmethod``, ``classmethod``, ``property``, property accessor, or
    ``cached_property`` has no kind, a root-verb name is HTTP, and any other method (also one
    with a user decorator) is a private method.
    """
    if method.name.startswith("_"):
        return None
    names = [decorator.name for decorator in method.decorators]
    for name in names:
        if name in KIND_DECORATORS:
            return KIND_DECORATORS[name]
    if any(name in HTTP_DECORATORS for name in names):
        return "http"
    if any(name in PLAIN_PYTHON_DECORATORS for name in names):
        return None
    if method.name in ROOT_VERBS:
        return "http"
    return "private"


def is_context_method(method: SourceMethod) -> bool:
    """True for every method kind: each one runs with the endpoint context as ``self``."""
    return method_kind(method) is not None


def kind_decorators(method: SourceMethod) -> tuple[SourceDecorator, ...]:
    """The ``@watch``, ``@job``, and ``@network`` decorators of ``method``, in source order."""
    return tuple(d for d in method.decorators if d.name in KIND_DECORATORS)


__all__ = [
    "HTTP_DECORATORS",
    "KIND_DECORATORS",
    "ROOT_VERBS",
    "PLAIN_PYTHON_DECORATORS",
    "MethodKind",
    "is_context_method",
    "kind_decorators",
    "method_kind",
]
