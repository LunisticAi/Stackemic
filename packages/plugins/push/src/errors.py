"""Errors of the push application."""

from __future__ import annotations

from stackemic.errors import ValidationError


class PushPayloadTooLarge(ValidationError):
    """The encrypted payload does not fit the limit of the platform."""

    def __init__(self, platform: str, size: int, limit: int) -> None:
        super().__init__(f"push payload too large for {platform}: {size} bytes, limit {limit}")
        self.platform = platform
        self.size = size
        self.limit = limit
