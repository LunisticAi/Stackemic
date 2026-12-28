from __future__ import annotations

from typing import Any


class MCPInvocationError(RuntimeError):
    def __init__(self, message: str, *, status: int, payload: Any) -> None:
        self.status = int(status)
        self.payload = payload
        super().__init__(message)
