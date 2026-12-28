from __future__ import annotations

from typing import Any


class CliInvocationError(Exception):
    def __init__(
        self,
        message: str = "",
        *,
        status: int = 1,
        code: str = "cli_invocation_error",
        details: Any = None,
    ) -> None:
        self.status = status
        self.code = code
        self.details = details
        super().__init__(message)
