"""Stable embedding identity shared by providers, vectors, and the runtime."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Mapping


def fingerprint_payload(payload: Mapping[str, Any]) -> str:
    """Return the SHA-256 fingerprint of a JSON-compatible payload."""

    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _required_identity_text(field: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"Embedding identity {field} must be a non-empty, trimmed string")
    return value


def _prefix_text(field: str, value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError(f"Embedding identity {field} must be a string")
    return value


@dataclass(frozen=True)
class EmbeddingIdentity:
    """Immutable identity for one exact embedding implementation.

    Every field changes the produced vectors, so every field is part of the fingerprint.
    Device, batch size, execution mode, and offline flags are not identity.
    """

    provider: str
    model: str
    revision: str
    dimensions: int
    query_prefix: str = ""
    document_prefix: str = ""
    normalize: bool = False
    max_tokens: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "provider", _required_identity_text("provider", self.provider))
        object.__setattr__(self, "model", _required_identity_text("model", self.model))
        object.__setattr__(self, "revision", _required_identity_text("revision", self.revision))
        if (
            isinstance(self.dimensions, bool)
            or not isinstance(self.dimensions, int)
            or self.dimensions <= 0
        ):
            raise ValueError("Embedding identity dimensions must be a positive integer")
        _prefix_text("query_prefix", self.query_prefix)
        _prefix_text("document_prefix", self.document_prefix)
        if not isinstance(self.normalize, bool):
            raise ValueError("Embedding identity normalize must be a boolean")
        if self.max_tokens is not None and (
            isinstance(self.max_tokens, bool)
            or not isinstance(self.max_tokens, int)
            or self.max_tokens <= 0
        ):
            raise ValueError("Embedding identity max_tokens must be a positive integer or None")

    @property
    def fingerprint(self) -> str:
        return fingerprint_payload(self._payload())

    def _payload(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "revision": self.revision,
            "dimensions": self.dimensions,
            "query_prefix": self.query_prefix,
            "document_prefix": self.document_prefix,
            "normalize": self.normalize,
            "max_tokens": self.max_tokens,
        }

    def as_dict(self) -> dict[str, Any]:
        return {**self._payload(), "fingerprint": self.fingerprint}


__all__ = ["EmbeddingIdentity", "fingerprint_payload"]
