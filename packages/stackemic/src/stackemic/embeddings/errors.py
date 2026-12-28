"""Errors raised by the embedding runtime and providers."""

from __future__ import annotations

from typing import Any

from stackemic.core.errors.types import StackemicError

# Codes of a remote provider failure: HTTP status of the Stackemic response, and whether the
# same call can succeed later.
_REMOTE_CODES: dict[str, tuple[int, bool]] = {
    "embedding_rate_limited": (503, True),
    "embedding_provider_unavailable": (503, True),
    "embedding_auth_failed": (502, False),
    "embedding_request_rejected": (502, False),
}


class EmbeddingError(StackemicError):
    """Raised when text cannot be embedded.

    `retryable` is True when the same call can succeed later: the provider rate-limited it
    or was unavailable after the provider client's own retries.
    """

    status = 500
    code = "embedding_error"

    def __init__(
        self,
        message: str,
        *,
        code: str = "embedding_error",
        details: dict[str, Any] | None = None,
    ) -> None:
        status, retryable = _REMOTE_CODES.get(code, (None, False))
        super().__init__(message, code=code, status=status, details=details)
        self.retryable = retryable


__all__ = ["EmbeddingError"]
