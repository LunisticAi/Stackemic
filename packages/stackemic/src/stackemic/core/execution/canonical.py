"""Canonical JSON form of validated request values.

Request preflights, such as idempotency, compare requests by their payload. The
validated payload holds Python values (Pydantic models, datetimes, UUIDs, sets).
This module turns them into plain JSON values with one form for one meaning:

- a model becomes a mapping of every field name to its value, defaults included,
  so a request that leaves out a field and one that sends its default are equal;
- a set becomes a list in a stable order, independent of hash randomization;
- other values use the Pydantic JSON form (ISO datetimes, UUID strings, enum values).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from enum import Enum
from typing import Any

from pydantic import BaseModel as PydanticBaseModel
from pydantic_core import PydanticSerializationError, to_jsonable_python

__all__ = ["CanonicalJSONError", "canonical_json_payload", "canonical_json_value"]


class CanonicalJSONError(TypeError):
    """A value has no canonical JSON form."""


def canonical_json_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return the canonical JSON form of one validated request payload."""
    return {str(key): canonical_json_value(value) for key, value in payload.items()}


def canonical_json_value(value: Any) -> Any:
    """Return the canonical JSON form of one validated value."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Enum):
        return canonical_json_value(value.value)
    if isinstance(value, str):
        return str(value)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CanonicalJSONError(f"Non-finite number {value!r} has no JSON form.")
        return float(value)
    if isinstance(value, PydanticBaseModel):
        mapping = {name: getattr(value, name) for name in type(value).model_fields}
        mapping.update(value.model_extra or {})
        return canonical_json_value(mapping)
    if is_dataclass(value) and not isinstance(value, type):
        return canonical_json_value(
            {field.name: getattr(value, field.name) for field in fields(value)}
        )
    if isinstance(value, Mapping):
        return {str(key): canonical_json_value(item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        items = [canonical_json_value(item) for item in value]
        return sorted(items, key=_sort_key)
    if isinstance(value, (list, tuple)):
        return [canonical_json_value(item) for item in value]
    try:
        converted = to_jsonable_python(value)
    except PydanticSerializationError as exc:
        raise CanonicalJSONError(f"Value of type {type(value).__name__} has no JSON form.") from exc
    if converted is value:
        raise CanonicalJSONError(f"Value of type {type(value).__name__} has no JSON form.")
    return canonical_json_value(converted)


def _sort_key(item: Any) -> str:
    return json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
