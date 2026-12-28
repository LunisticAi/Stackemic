"""Leaf resolution of plain annotation defaults on model fields.

A model field declared as ``flag: bool = False`` carries its default as a plain
class attribute. ORM mapping and field contracts both read it through
``plain_field_default`` so the insert default, the constructor default, and the
published field contract always agree.

Only JSON scalars (``bool``, ``int``, ``float``, ``str``) qualify, because field
contracts publish the default to generated clients. Other values are rejected at
class definition instead of being dropped: mutable containers would share one
object across rows, and the remaining types have no JSON contract form.
"""

from __future__ import annotations

import datetime as _dt
import decimal
import enum
import uuid
from typing import Any

_PLAIN_DEFAULT_TYPES: tuple[type, ...] = (bool, int, float, str)
_MUTABLE_DEFAULT_TYPES: tuple[type, ...] = (list, dict, set, bytearray)
_NON_JSON_DEFAULT_TYPES: tuple[type, ...] = (
    bytes,
    tuple,
    frozenset,
    decimal.Decimal,
    _dt.date,
    _dt.time,
    _dt.timedelta,
    uuid.UUID,
    enum.Enum,
)


def plain_field_default(value: Any, *, field_name: str) -> tuple[bool, Any]:
    """Return ``(has_default, default)`` for a plain annotation default.

    Column declarations, mapped attributes, descriptors, and ``None`` are not
    plain defaults and return ``(False, None)``.

    Raises:
        TypeError: The value is a mutable container or has no JSON form.
    """
    if isinstance(value, _MUTABLE_DEFAULT_TYPES):
        raise TypeError(
            f"Field {field_name!r} uses a mutable default {type(value).__name__}; "
            "one object would be shared by every row. Declare "
            "Column(JSON, default=<factory>) instead."
        )
    if isinstance(value, _NON_JSON_DEFAULT_TYPES):
        raise TypeError(
            f"Field {field_name!r} uses a plain default of type {type(value).__name__}; "
            "plain annotation defaults must be bool, int, float, or str. Declare "
            "Column(<type>, default=...) for other values."
        )
    if isinstance(value, _PLAIN_DEFAULT_TYPES):
        return True, value
    return False, None
