"""Typed JSON encoding of column values for replication."""

from __future__ import annotations

import base64
import datetime as dt
import decimal
import enum
import uuid
from typing import Any

from .blobs import BlobRef, parse_blob_ref


def encode_value(value: Any) -> Any:
    if isinstance(value, enum.Enum):
        return encode_value(value.value)
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dt.datetime):
        return {"$t": "datetime", "v": value.isoformat()}
    if isinstance(value, dt.date):
        return {"$t": "date", "v": value.isoformat()}
    if isinstance(value, dt.time):
        return {"$t": "time", "v": value.isoformat()}
    if isinstance(value, decimal.Decimal):
        return {"$t": "decimal", "v": str(value)}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"$t": "bytes", "v": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, uuid.UUID):
        return {"$t": "uuid", "v": str(value)}
    if isinstance(value, BlobRef):
        return {"$t": "blob", "v": f"{value.sha256}:{value.size}"}
    if isinstance(value, (dict, list)):
        return {"$t": "json", "v": value}
    raise TypeError(f"cannot replicate value of type {type(value).__name__}")


def decode_value(raw: Any) -> Any:
    if not isinstance(raw, dict):
        return raw
    tag = raw.get("$t")
    value: Any = raw.get("v")
    if tag == "datetime":
        return dt.datetime.fromisoformat(value)
    if tag == "date":
        return dt.date.fromisoformat(value)
    if tag == "time":
        return dt.time.fromisoformat(value)
    if tag == "decimal":
        return decimal.Decimal(value)
    if tag == "bytes":
        return base64.b64decode(value)
    if tag == "uuid":
        return uuid.UUID(value)
    if tag == "blob":
        return parse_blob_ref(value)
    if tag == "json":
        return value
    raise TypeError(f"unknown replicated value tag: {tag!r}")


__all__ = ["decode_value", "encode_value"]
