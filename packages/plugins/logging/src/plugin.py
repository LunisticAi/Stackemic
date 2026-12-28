from __future__ import annotations

from typing import Any

from stackemic.plugins.sdk import PluginContext, PluginContribution
from stackemic.runtime.http.request_logging import RequestIdMiddleware, RequestLoggingMiddleware


class Logging:
    name = "logging"

    def __init__(self, **options: Any) -> None:
        self.options = dict(options)

    def build(self, ctx: PluginContext) -> PluginContribution:
        return PluginContribution(
            middlewares=(
                (RequestLoggingMiddleware, dict(self.options)),
                (RequestIdMiddleware, {}),
            )
        )


__all__ = ["Logging"]
