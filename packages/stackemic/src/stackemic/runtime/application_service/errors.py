"""Base errors of the installed application runtime, shared by its leaf modules."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class ApplicationRuntimeError(RuntimeError):
    """Raised when the installed application runtime cannot be used."""


class ApplicationRuntimeStartupError(ApplicationRuntimeError):
    """One structured terminal startup or replacement failure."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: str = "failed",
        evidence: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.evidence = dict(evidence or {})


__all__ = ["ApplicationRuntimeError", "ApplicationRuntimeStartupError"]
