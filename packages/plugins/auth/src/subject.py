"""Convert the subject of a token to the key type of the user model."""

from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import inspect

_INTEGER = re.compile(r"-?(?:0|[1-9][0-9]{0,18})")
_MAX_INTEGER = 2**63 - 1


def subject_identity(user_model: Any, subject: Any) -> Any | None:
    """Return ``subject`` as a key of ``user_model``, or ``None`` when it cannot be one.

    The mapped column decides the type, so two different subjects never select the
    same user: a text key matches the exact text, and an integer key accepts only the
    canonical decimal form.
    """
    if isinstance(subject, bool) or not isinstance(subject, (str, int)):
        return None
    key_type = _key_type(user_model)
    if key_type is int:
        return _integer_identity(subject)
    if key_type is uuid.UUID:
        return _uuid_identity(subject)
    if key_type is str:
        return str(subject)
    return subject


def _key_type(user_model: Any) -> type | None:
    mapper = inspect(user_model, raiseerr=False)
    if mapper is None or len(mapper.primary_key) != 1:
        return None
    try:
        python_type: type = mapper.primary_key[0].type.python_type
    except NotImplementedError:
        return None
    return python_type


def _integer_identity(subject: str | int) -> int | None:
    if isinstance(subject, str):
        if _INTEGER.fullmatch(subject) is None:
            return None
        subject = int(subject)
    return subject if -_MAX_INTEGER - 1 <= subject <= _MAX_INTEGER else None


def _uuid_identity(subject: str | int) -> uuid.UUID | None:
    if not isinstance(subject, str):
        return None
    try:
        return uuid.UUID(subject)
    except ValueError:
        return None


__all__ = ["subject_identity"]
