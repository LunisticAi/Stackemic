from __future__ import annotations

from typing import Any

from stackemic.core.execution.policies.normalize import merge_policy_maps, normalize_policies
from stackemic.runtime.boot.bootstrap.state import RuntimeState
from stackemic.runtime.boot.config.plugins import resolve_plugin_state

# The defaults of an application that states no policy. They are not a choice of its author,
# so they do not override the routes of a merged child.
BUILT_IN_POLICY_DEFAULTS: dict[str, Any] = {
    "auth": {"enabled": True, "required": True},
    "validation": {"enabled": True},
}


def init_plugins(
    state: RuntimeState,
    instance: Any,
    *,
    plugins: Any,
    policy_defaults: dict[str, Any] | None,
) -> RuntimeState:
    resolved_plugins, resolved_model_plugins = resolve_plugin_state(
        instance,
        plugins=plugins,
    )
    instance._model_plugins = resolved_model_plugins
    state.resolved_plugins = resolved_plugins
    state.resolved_model_plugins = resolved_model_plugins

    authored = normalize_policies(dict(policy_defaults or {}))
    built_in = normalize_policies(BUILT_IN_POLICY_DEFAULTS)
    instance.policy_defaults = merge_policy_maps(built_in, {**built_in, **authored})
    instance.authored_policy_names = frozenset(authored)
    return state


__all__ = ["BUILT_IN_POLICY_DEFAULTS", "init_plugins"]
