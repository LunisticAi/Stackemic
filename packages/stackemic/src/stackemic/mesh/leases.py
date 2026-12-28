"""Lease data model and input validation."""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, Callable, Literal, Mapping

from .config import LEASE_NAME
from .lease_errors import LeaseLost

__all__ = [
    "DEFAULT_TTL_SECONDS",
    "MAX_METADATA_BYTES",
    "MIN_TTL_SECONDS",
    "NETWORK_TASK_NAME",
    "Lease",
    "LeaseRecord",
    "LeaseScope",
    "LeaseView",
    "decode_metadata",
    "encode_metadata",
    "new_request_id",
    "validate_lease_name",
    "validate_network_task_name",
    "validate_ttl",
]

NETWORK_TASK_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}")
MAX_METADATA_BYTES = 4096
DEFAULT_TTL_SECONDS = 30.0
MIN_TTL_SECONDS = 1.0
LeaseScope = Literal["local", "network"]


@dataclass(frozen=True)
class LeaseRecord:
    """The authority row of one lease."""

    application: str
    name: str
    token: int
    holder: str | None
    request_id: str | None
    ttl_seconds: float
    metadata: Mapping[str, Any]
    acquired_at: float | None

    def view(self) -> "LeaseView":
        return LeaseView(
            name=self.name,
            token=self.token,
            holder=self.holder,
            ttl_seconds=self.ttl_seconds,
            acquired_at=self.acquired_at,
            metadata=self.metadata,
        )


@dataclass(frozen=True)
class LeaseView:
    """What ``get`` and ``list`` return."""

    name: str
    token: int
    holder: str | None
    ttl_seconds: float
    acquired_at: float | None
    metadata: Mapping[str, Any]


@dataclass(eq=False)
class Lease:
    """What the holder has: a token, and a deadline on the holder clock."""

    name: str
    token: int
    holder: str
    ttl_seconds: float
    metadata: Mapping[str, Any]
    scope: LeaseScope
    request_id: str
    lost: asyncio.Event
    _deadline: float
    _clock: Callable[[], float]
    _transaction: Callable[[], AbstractAsyncContextManager[None]] | None = None

    def valid(self) -> bool:
        return not self.lost.is_set() and self._clock() < self._deadline

    def check(self) -> None:
        if not self.valid():
            raise LeaseLost(f"lease {self.name!r} (token {self.token}) is lost")

    def transaction(self) -> AbstractAsyncContextManager[None]:
        if self._transaction is None:
            raise RuntimeError("Lease.transaction() is available in a @network Stack method")
        return self._transaction()


def validate_lease_name(name: str) -> str:
    if not isinstance(name, str) or LEASE_NAME.fullmatch(name) is None:
        raise ValueError(
            f"Invalid lease name {name!r}: use 1-128 characters from letters, digits, and . _ : / -, "
            "starting with a letter or digit."
        )
    return name


def validate_network_task_name(name: str) -> str:
    if not isinstance(name, str) or NETWORK_TASK_NAME.fullmatch(name) is None:
        raise ValueError("Network task name must match ^[a-z0-9][a-z0-9._-]{0,62}$.")
    return name


def validate_ttl(ttl_seconds: float) -> float:
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)):
        raise ValueError(f"ttl_seconds must be a number, got {ttl_seconds!r}.")
    if ttl_seconds < MIN_TTL_SECONDS:
        raise ValueError(f"ttl_seconds must be at least {MIN_TTL_SECONDS}, got {ttl_seconds!r}.")
    return float(ttl_seconds)


def encode_metadata(metadata: Mapping[str, Any] | None) -> str:
    """Return canonical JSON for a metadata mapping."""
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, Mapping):
        raise ValueError("Lease metadata must be a mapping.")
    try:
        encoded = json.dumps(dict(metadata), sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Lease metadata must be JSON-serializable: {exc}") from exc
    if len(encoded.encode("utf-8")) > MAX_METADATA_BYTES:
        raise ValueError(f"Lease metadata is larger than {MAX_METADATA_BYTES} bytes.")
    return encoded


def decode_metadata(encoded: str) -> dict[str, Any]:
    decoded = json.loads(encoded) if encoded else {}
    if not isinstance(decoded, dict):
        raise ValueError("Stored lease metadata is not an object.")
    return decoded


def new_request_id() -> str:
    return uuid.uuid4().hex
