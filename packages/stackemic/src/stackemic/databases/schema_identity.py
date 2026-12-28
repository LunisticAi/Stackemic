"""Storage-neutral helpers for opaque database identity."""

from __future__ import annotations

import hashlib
from pathlib import Path


def opaque_database_identity(*, backend: str, target: Path) -> str:
    payload = f"{backend}\0{target.expanduser().resolve()}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


__all__ = ["opaque_database_identity"]
