"""Authentication runtime plugin."""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from stackemic.plugins.sdk import (
    CallContext,
    ConfiguredPlugin,
    PluginContext,
    PluginContribution,
)

from .config import AuthConfig
from .context import get_current_user, set_current_user
from .runtime import SessionAuthResolver


class Auth(ConfiguredPlugin, name="auth"):
    """Configure constructor-level auth runtime via plugin wiring."""

    __stackemic_provider_requires_configuration__ = True

    config: AuthConfig | None = None
    auth_policy: Optional[Callable[[Any, Any, Dict[str, Any]], None]] = None

    def is_ready(self) -> bool:
        return isinstance(self.config, AuthConfig)

    def build(self, _ctx: PluginContext) -> PluginContribution:
        config = self.config
        if not isinstance(config, AuthConfig):
            return PluginContribution()

        def _init(app: Any, scope: Any) -> None:
            resolver = SessionAuthResolver(config)
            app._auth_runtimes[scope.id] = resolver
            if scope.kind == "app":
                app.auth = config
                app._auth_runtime = resolver
            if self.auth_policy is not None:
                app._auth_policies[scope.id] = self.auth_policy
                if scope.kind == "app":
                    app.auth_policy = self.auth_policy

        return PluginContribution(
            call_context=(CallContext("auth.current_user", get_current_user, set_current_user),),
            runtime_initializers=(_init,),
            default_policies=((_ctx.scope.id, {"auth": {"enabled": True, "required": True}}),),
            provided_capabilities=("auth",),
        )


__all__ = ["Auth"]
