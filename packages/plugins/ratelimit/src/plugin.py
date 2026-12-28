from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from stackemic.plugins.sdk import PluginContext, PluginContribution


class RateLimit:
    name = "ratelimit"

    def __init__(
        self,
        *,
        default_limit: str | None = None,
        limiter: Callable[[Any, Any, Mapping[str, Any]], Mapping[str, str] | None] | None = None,
    ) -> None:
        self.default_limit = default_limit
        self.limiter = limiter

    def build(self, ctx: PluginContext) -> PluginContribution:
        defaults: tuple[tuple[str, dict[str, Any]], ...] = ()
        if self.default_limit:
            defaults = (
                (
                    ctx.scope.id,
                    {"rate_limit": {"enabled": True, "limit": self.default_limit}},
                ),
            )

        initializers: tuple[Callable[[Any, Any], None], ...] = ()
        if self.limiter is not None or self.default_limit:
            initializers = (self._configure_limiter,)

        return PluginContribution(
            default_policies=defaults,
            runtime_initializers=initializers,
        )

    def _configure_limiter(self, app: Any, scope: Any) -> None:
        if self.limiter is None:
            raise RuntimeError(
                "RateLimit(default_limit=...) requires a limiter callable; "
                "rate limiting cannot be enabled without a production-safe backend."
            )
        scope_id = str(getattr(scope, "id", "") or "app")
        policies = getattr(app, "_rate_limit_policies", None)
        if isinstance(policies, dict):
            policies[scope_id] = self.limiter
        if scope_id == "app":
            app.rate_limit_policy = self.limiter


__all__ = ["RateLimit"]
