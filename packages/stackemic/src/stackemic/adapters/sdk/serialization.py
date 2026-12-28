from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel as PydanticBaseModel

_SERIALIZATION_EXCLUDE_ATTRIBUTE = "__serialization_exclude__"


def _serialization_exclusions(value: Any) -> frozenset[str]:
    exclusions: set[str] = set()
    for owner in type(value).__mro__:
        declared = owner.__dict__.get(_SERIALIZATION_EXCLUDE_ATTRIBUTE)
        if isinstance(declared, str):
            exclusions.add(declared)
            continue
        if isinstance(declared, (set, frozenset, list, tuple)):
            exclusions.update(item for item in declared if isinstance(item, str))
    return frozenset(exclusions)


def _exclude_serialization_fields(value: Any, mapping: Any) -> Any:
    if not isinstance(mapping, dict):
        return mapping
    exclusions = _serialization_exclusions(value)
    if not exclusions:
        return mapping
    return {key: item for key, item in mapping.items() if str(key) not in exclusions}


def to_json_compatible(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): to_json_compatible(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_json_compatible(item) for item in value]
    if isinstance(value, PydanticBaseModel):
        exclusions = _serialization_exclusions(value)
        return to_json_compatible(
            _exclude_serialization_fields(
                value,
                value.model_dump(mode="json", exclude=exclusions),
            )
        )
    if hasattr(value, "model_dump") and callable(getattr(value, "model_dump")):
        return to_json_compatible(_exclude_serialization_fields(value, value.model_dump()))
    if is_dataclass(value) and not isinstance(value, type):
        dataclass_values = {field.name: getattr(value, field.name) for field in fields(value)}
        return to_json_compatible(_exclude_serialization_fields(value, dataclass_values))
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    table = getattr(value, "__table__", None)
    columns = getattr(table, "columns", None)
    if columns is not None:
        exclusions = _serialization_exclusions(value)
        return {
            str(column.name): to_json_compatible(getattr(value, str(column.name)))
            for column in columns
            if str(column.name) not in exclusions
        }
    if hasattr(value, "dict") and callable(getattr(value, "dict")):
        try:
            return to_json_compatible(_exclude_serialization_fields(value, value.dict()))
        except Exception:
            pass
    if hasattr(value, "__dict__") and not isinstance(value, type):
        exclusions = _serialization_exclusions(value)
        public_items = {
            str(key): item
            for key, item in vars(value).items()
            if not str(key).startswith("_") and str(key) not in exclusions and not callable(item)
        }
        if public_items:
            return to_json_compatible(public_items)
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except Exception:
            return repr(value)
    return value
