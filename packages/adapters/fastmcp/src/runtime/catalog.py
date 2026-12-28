"""JSON descriptions of native configuration, separate from live objects."""

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel


def catalog_value(value: Any) -> Any:
    """Describe native objects without serializing their state or repr."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json", exclude_none=True)
    if isinstance(value, Mapping):
        return {str(key): catalog_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [catalog_value(item) for item in value]
    kind = type(value)
    return {"configured": True, "type": f"{kind.__module__}.{kind.__qualname__}"}
