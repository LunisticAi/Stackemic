"""Column lookup shared by the query filter and sort helpers."""

from __future__ import annotations

from typing import Any


def _column(model: Any, name: str) -> Any:
    """Return the mapped column attribute ``name`` of ``model``.

    Relationships, methods and unmapped attributes are refused, so a request parameter can only
    name a column of the model.
    """

    from sqlalchemy import inspect

    columns = {attribute.key for attribute in inspect(model).column_attrs}
    if name not in columns:
        raise ValueError(f"unknown field {name!r} for {model.__name__}")
    return getattr(model, name)
