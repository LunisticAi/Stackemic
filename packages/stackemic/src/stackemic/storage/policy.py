from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class UploadPolicy:
    max_bytes: int
    allowed_types: tuple[str, ...] = ()
    allowed_extensions: tuple[str, ...] = ()
    chunk_size: int = 1024 * 1024
    allow_overwrite: bool = False
