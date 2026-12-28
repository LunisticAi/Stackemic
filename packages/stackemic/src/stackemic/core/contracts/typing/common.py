"""Shared annotation shapes and normalization primitives."""

from __future__ import annotations

import types
from dataclasses import dataclass
from typing import Annotated, Any, Union, get_args, get_origin


class AnnotationResolutionError(TypeError):
    """Raised when a request annotation cannot become a concrete Python object."""


@dataclass(frozen=True)
class UnresolvedReturnAnnotation:
    """Explicit metadata for a return annotation that cannot be resolved."""

    expression: Any
    error: str


@dataclass(frozen=True, order=True)
class CanonicalAnnotation:
    """Metadata-free value-type shape used by runtime and source tooling."""

    kind: str
    name: str = ""
    args: tuple["CanonicalAnnotation", ...] = ()

    def render(self) -> str:
        if self.kind == "any":
            return "Any"
        if self.kind == "none":
            return "None"
        if self.kind == "literal":
            return self.name
        if self.kind == "ellipsis":
            return "..."
        if self.kind == "parameters":
            return f"[{', '.join(item.render() for item in self.args)}]"
        if self.kind == "union":
            ordered = sorted(self.args, key=lambda item: (item.kind == "none", item.render()))
            return " | ".join(item.render() for item in ordered)
        if self.args:
            return f"{self.name}[{', '.join(item.render() for item in self.args)}]"
        return self.name


_GENERIC_NAMES = {
    "AsyncGenerator": "AsyncGenerator",
    "AsyncIterable": "AsyncIterable",
    "AsyncIterator": "AsyncIterator",
    "Awaitable": "Awaitable",
    "Callable": "Callable",
    "Collection": "Collection",
    "Coroutine": "Coroutine",
    "DefaultDict": "defaultdict",
    "Deque": "deque",
    "Dict": "dict",
    "FrozenSet": "frozenset",
    "Generator": "Generator",
    "Iterable": "Iterable",
    "Iterator": "Iterator",
    "List": "list",
    "Mapping": "Mapping",
    "MutableMapping": "MutableMapping",
    "Sequence": "Sequence",
    "Set": "set",
    "Tuple": "tuple",
    "Type": "type",
}
_SPECIAL_NAMES = {
    "Any": "Any",
    "NoneType": "None",
    "Optional": "Optional",
    "Union": "Union",
    "Annotated": "Annotated",
    "Literal": "Literal",
    "Mapped": "Mapped",
}
_QUALIFIED_PREFIXES = (
    "builtins.",
    "collections.abc.",
    "sqlalchemy.orm.base.",
    "sqlalchemy.orm.",
    "typing.",
    "typing_extensions.",
)


def unwrap_field_annotation(annotation: Any) -> Any:
    """Remove ORM ownership wrappers while retaining the model's value metadata."""
    origin = get_origin(annotation)
    candidate = origin or annotation
    candidate_name = str(getattr(candidate, "__qualname__", getattr(candidate, "__name__", "")))
    candidate_module = str(getattr(candidate, "__module__", ""))
    if candidate_name == "Mapped" and candidate_module.startswith("sqlalchemy.orm"):
        args = get_args(annotation)
        if len(args) == 1:
            return args[0]
    return annotation


def unwrap_optional_annotation(annotation: Any) -> tuple[Any, bool]:
    """Return the value annotation without one ORM/Annotated/optional shell."""
    candidate = unwrap_field_annotation(annotation)
    origin = get_origin(candidate)
    args = get_args(candidate)
    if origin is Annotated:
        return unwrap_optional_annotation(args[0]) if args else (Any, False)
    if origin in (Union, types.UnionType) and type(None) in args:
        non_none = tuple(arg for arg in args if arg is not type(None))
        if len(non_none) == 1:
            return non_none[0], True
        return candidate, True
    return candidate, False


def _canonical_union(
    values: Any,
) -> CanonicalAnnotation:
    members: set[CanonicalAnnotation] = set()
    for value in values:
        if value.kind == "union":
            members.update(value.args)
        else:
            members.add(value)
    if len(members) == 1:
        return next(iter(members))
    return CanonicalAnnotation("union", args=tuple(sorted(members)))


def _is_request_optional_extension(
    expected: CanonicalAnnotation,
    authored: CanonicalAnnotation,
) -> bool:
    if expected.kind in {"any", "none"} or authored.kind != "union":
        return False
    non_none = tuple(member for member in authored.args if member.kind != "none")
    if len(non_none) == len(authored.args):
        return False
    return _canonical_union(non_none) == expected


def _runtime_name(annotation: Any) -> str:
    raw_name = str(
        getattr(annotation, "__qualname__", getattr(annotation, "__name__", "")) or str(annotation)
    )
    module = str(getattr(annotation, "__module__", "") or "")
    if module and module not in {
        "builtins",
        "collections.abc",
        "typing",
        "typing_extensions",
    }:
        raw_name = f"{module}.{raw_name}"
    return _normalize_name(raw_name)


def _normalize_name(name: str) -> str:
    normalized = str(name or "").strip().strip("'\"")
    changed = True
    while changed:
        changed = False
        for prefix in _QUALIFIED_PREFIXES:
            if normalized.startswith(prefix):
                normalized = normalized[len(prefix) :]
                changed = True
                break
    if "." not in normalized and normalized in _GENERIC_NAMES:
        return _GENERIC_NAMES[normalized]
    if "." not in normalized and normalized in _SPECIAL_NAMES:
        return _SPECIAL_NAMES[normalized]
    if normalized == "<class 'NoneType'>":
        return "None"
    return normalized


def _canonical_literal_value(value: Any) -> CanonicalAnnotation:
    return CanonicalAnnotation(
        "literal",
        "..." if value is Ellipsis else repr(value),
    )
