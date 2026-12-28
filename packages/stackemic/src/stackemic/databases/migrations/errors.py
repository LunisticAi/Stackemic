"""The one error type of the migration integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class MigrationError(RuntimeError):
    def __init__(
        self, code: str, message: str, *, details: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "details": self.details, "message": self.message}
