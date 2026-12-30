"""Client-facing identity of a registered stack."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

from ..models.base import BaseModel

_STACK_BASE_MODULE = "stackemic.core.stacks.stack"


class StackIdentity(NamedTuple):
    """One registered stack as generated clients and runtime topology see it."""

    stack_id: str
    name: str
    primary: type


class PublicNames:
    """The names and the URL paths that an application publishes for the classes of its stacks.

    A root can put a prefix before the class names of a merged application, and a path before
    its routes. A class that two applications use keeps those of the first one, and the root
    comes first.
    """

    def __init__(self, stacks: Iterable[tuple[type, str, str]] = ()) -> None:
        self._prefixes: dict[type, str] = {}
        self._paths: dict[type, str] = {}
        for stack, prefix, path in stacks:
            for owner in stack_classes(stack):
                self._prefixes.setdefault(owner, prefix)
                self._paths.setdefault(owner, path)

    def prefix(self, owner: type) -> str:
        return self._prefixes.get(owner, "")

    def path(self, owner: type) -> str:
        """The path before the routes of a class, without the ``prefix`` of the root."""
        return self._paths.get(owner, "")

    def name(self, owner: type) -> str:
        return public_class_name(owner, self.prefix(owner))


def public_class_name(owner: type, name_prefix: str) -> str:
    """Put the prefix before a class name; the framework's ``BaseModel`` keeps its own name."""
    return owner.__name__ if owner is BaseModel else f"{name_prefix}{owner.__name__}"


def stack_classes(stack: Any) -> Iterable[type]:
    get_injected_models = getattr(stack, "get_injected_models", None)
    injected = get_injected_models() if callable(get_injected_models) else None
    candidates = (
        stack,
        getattr(stack, "_latest_subclass", None),
        *getattr(stack, "_regular_models", ()),
        *getattr(stack, "_constellations", ()),
        *getattr(stack, "_surface_classes", ()),
        *(injected or {}).values(),
    )
    return (item for item in candidates if isinstance(item, type) and item is not BaseModel)


def default_route_base(owner: type, *, name_prefix: str = "") -> str:
    """The first path segment of the routes of a class: an authored value, or its name."""
    return (
        getattr(owner, "__route__", None)
        or getattr(owner, "__tablename__", None)
        or f"{name_prefix}{owner.__name__}".lower()
    )


def model_identifier(value: Any) -> str:
    """Return the ``module:Name`` identity of a model or stack class."""
    module = getattr(value, "__module__", "unknown")
    name = getattr(value, "__name__", getattr(value, "__class__", object).__name__)
    return f"{module}:{name}"


def stack_identity(stack: type) -> StackIdentity:
    """Return the identity, name, and primary model of a registered stack.

    An anonymous ``Stack(Model)`` has no authored class, so its model supplies
    its identity and name. An authored Stack class keeps its own identity and
    name, so two authored stacks that compose the same primary model stay
    distinct. An authored stack whose primary model does not own a table, such
    as a single-base ``Stack(BaseModel)`` table or a route-only surface, is its
    own primary model.
    """
    primary = stack.get_primary_basemodel() if hasattr(stack, "get_primary_basemodel") else None
    if stack.__module__ == _STACK_BASE_MODULE and isinstance(primary, type):
        return StackIdentity(model_identifier(primary), primary.__name__, primary)
    if not isinstance(primary, type) or "__table__" not in vars(primary):
        return StackIdentity(model_identifier(stack), stack.__name__, stack)
    return StackIdentity(model_identifier(stack), stack.__name__, primary)
