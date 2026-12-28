"""Database-neutral persisted-model graph collection."""

from __future__ import annotations

from typing import Any, Iterable, List, Sequence, Type


def _unwrap_constellations(entry: Type[Any]) -> Sequence[Type[Any]]:
    """Return the constellation companions composed onto a Stack class.

    Constellations are persisted companion models: once composed through
    ``Stack(...)`` their table-name templates are resolved and the ORM mapping
    exists. Authored-but-uncomposed constellations keep a ``{placeholder}``
    tablename, are never concrete-mapped, and therefore carry no ``__table__``;
    ``collect_persisted_models`` drops them, so unresolved templates can never
    leak into schema collection.
    """

    getter = getattr(entry, "get_constellations", None)
    if not callable(getter):
        return ()
    return tuple(getter() or ())


def _unwrap_models(entry: Type[Any]) -> Sequence[Type[Any]]:
    """Return the entry itself when it has a table, then the models that it composes."""

    getter = getattr(entry, "get_models", None)
    if not callable(getter):
        return (entry,)
    models = tuple(getter())
    if hasattr(entry, "__table__") and entry not in models:
        return (entry, *models)
    return models


def is_vector_table(model: type) -> bool:
    """Tell whether the table that this class declares lives in the vector backend.

    A named class over ``Stack(VectorModel)`` or ``Artefact(VectorModel)`` has an ORM mapping,
    which its constructor uses, but its rows are never stored in SQL. A plain Stack class does
    not inherit from its primary model, so the primary model decides.
    """

    from ...vectors.model import VectorModel

    return hasattr(model, "__table__") and issubclass(
        getattr(model, "_primary_model", None) or model, VectorModel
    )


def collect_persisted_models(stacks_or_models: Iterable[type]) -> List[type]:
    """Return every class that stores its rows in a SQL table, each one once."""

    from ..models.base import BaseModel

    collected: List[type] = []
    seen: set[type] = set()
    for entry in stacks_or_models:
        if not isinstance(entry, type):
            continue
        for model in (*_unwrap_models(entry), *_unwrap_constellations(entry)):
            if not isinstance(model, type):
                continue
            if not isinstance(model, type) or model is BaseModel:
                continue
            is_base_model = issubclass(model, BaseModel)
            is_stack_table = hasattr(model, "get_primary_basemodel") and hasattr(model, "__table__")
            is_factory_stack = hasattr(model, "get_config") and hasattr(model, "_factory_models")
            if not is_base_model and not is_stack_table and not is_factory_stack:
                continue
            if not hasattr(model, "__table__") or is_vector_table(model):
                continue
            if model in seen:
                continue
            seen.add(model)
            collected.append(model)
    return collected


__all__ = ["collect_persisted_models", "is_vector_table"]
