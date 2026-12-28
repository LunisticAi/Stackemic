"""Content-addressed blobs: the value that names a file on the node network."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, TypeGuard

from sqlalchemy import String
from sqlalchemy.types import TypeDecorator

SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")

# A blob is verified piece by piece. The layout depends only on the size, so every node
# computes the same pieces; a piece list (the raw SHA-256 digests of the pieces, in
# order) is at most MAX_PIECES * PIECE_DIGEST_BYTES = 32 KiB.
MIN_PIECE_BYTES = 1_048_576
MAX_PIECES = 1024
PIECE_DIGEST_BYTES = 32


def piece_bytes(size: int) -> int:
    """The piece size of a blob: a power of two of at least 1 MiB, for at most 1024 pieces."""

    target = max(MIN_PIECE_BYTES, -(-size // MAX_PIECES))
    return 1 << (target - 1).bit_length()


def piece_count(size: int) -> int:
    """The number of pieces of a blob of ``size`` bytes; 0 for an empty blob."""

    return -(-size // piece_bytes(size))


def piece_range(size: int, index: int) -> tuple[int, int]:
    """The offset and the length of piece ``index``."""

    step = piece_bytes(size)
    offset = index * step
    return offset, min(step, size - offset)


def valid_sha256(value: object) -> TypeGuard[str]:
    """Whether ``value`` is a SHA-256 digest: 64 lowercase hexadecimal characters."""

    return isinstance(value, str) and SHA256_PATTERN.fullmatch(value) is not None


@dataclass(frozen=True)
class BlobRef:
    """The SHA-256 digest and the size in bytes of one blob."""

    sha256: str
    size: int

    def __post_init__(self) -> None:
        if not valid_sha256(self.sha256):
            raise ValueError("blob sha256 must be 64 lowercase hexadecimal characters")
        if isinstance(self.size, bool) or not isinstance(self.size, int) or self.size < 0:
            raise ValueError("blob size must be an integer of zero or more")


def parse_blob_ref(text: str) -> BlobRef:
    """The ``BlobRef`` written as ``"<sha256>:<size>"``."""

    sha256, separator, size = str(text).partition(":")
    if not separator or not size.isdigit():
        raise ValueError(f"not a blob reference: {text!r}")
    return BlobRef(sha256, int(size))


class BlobRefType(TypeDecorator[BlobRef]):
    """A column that holds one BlobRef as ``"<sha256>:<size>"``."""

    impl = String(85)
    cache_ok = True

    @property
    def python_type(self) -> type[BlobRef]:
        return BlobRef

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        if value is None:
            return None
        if not isinstance(value, BlobRef):
            raise TypeError("a BlobRefType column takes a BlobRef")
        return f"{value.sha256}:{value.size}"

    def process_result_value(self, value: Any, dialect: Any) -> BlobRef | None:
        return None if value is None else parse_blob_ref(value)


__all__ = [
    "MAX_PIECES",
    "MIN_PIECE_BYTES",
    "PIECE_DIGEST_BYTES",
    "SHA256_PATTERN",
    "BlobRef",
    "BlobRefType",
    "parse_blob_ref",
    "piece_bytes",
    "piece_count",
    "piece_range",
    "valid_sha256",
]
