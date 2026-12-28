from __future__ import annotations

from stackemic.plugins.sdk import PluginContext, PluginContribution

DEFAULT_GZIP_MINIMUM_SIZE = 500


class Middleware:
    name = "middleware"

    def __init__(
        self, *, compression: bool = False, gzip_minimum_size: int = DEFAULT_GZIP_MINIMUM_SIZE
    ) -> None:
        self.compression = bool(compression)
        self.gzip_minimum_size = int(gzip_minimum_size)

    def build(self, ctx: PluginContext) -> PluginContribution:
        if not self.compression:
            return PluginContribution()
        try:
            from starlette.middleware.gzip import GZipMiddleware
        except ImportError as exc:
            raise RuntimeError(
                "Middleware(compression=True) requires the optional Starlette dependency. "
                "Install stackemic-middleware[compression]."
            ) from exc
        return PluginContribution(
            middlewares=((GZipMiddleware, {"minimum_size": self.gzip_minimum_size}),)
        )


__all__ = ["DEFAULT_GZIP_MINIMUM_SIZE", "Middleware"]
