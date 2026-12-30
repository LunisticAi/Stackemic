"""Policy plugin execution engine."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, cast

from stackemic.access import Access

from ..async_utils import maybe_await, run_coro_sync
from .auth import AuthPolicyPlugin
from .contracts import PolicyContext, PolicyPlugin
from .events import EventsPolicyPlugin
from .normalize import PolicyMap, _deep_clone, _is_enabled, merge_policy_maps, normalize_policies
from .rate_limit import RateLimitPolicyPlugin
from .validation import ValidationPolicyPlugin

_PERMISSION_KEYS = ("permissions", "require_all_permissions")


def tighten_policies(resolved: PolicyMap, mandatory: PolicyMap) -> PolicyMap:
    """Return ``resolved`` with every enabled policy of ``mandatory`` as a minimum."""

    tightened = {name: _deep_clone(config) for name, config in resolved.items()}
    for name, minimum in mandatory.items():
        if not _is_enabled(minimum, default=False):
            continue
        current = tightened.get(name, {})
        if name == "auth":
            tightened[name] = _tighten_auth(current, minimum)
        else:
            tightened[name] = merge_policy_maps({name: current}, {name: minimum})[name]
            tightened[name]["enabled"] = True
    return tightened


def _tighten_auth(current: Dict[str, Any], minimum: Dict[str, Any]) -> Dict[str, Any]:
    """Add the auth ``minimum`` of a host to the policy of a route.

    A route policy that is disabled asks for nothing, so only the minimum applies. When both
    name permissions, the caller must meet each requirement: the one of the host joins
    ``minimum_permissions`` and never the list of the route, where one name is enough.
    """

    if not _is_enabled(current):
        current = {}
    merged = merge_policy_maps({"auth": current}, {"auth": minimum})["auth"]
    merged["enabled"] = True
    merged["required"] = bool(current.get("required")) or bool(minimum.get("required"))
    if current.get("permissions") and minimum.get("permissions"):
        own, host = (
            {key: _deep_clone(config[key]) for key in _PERMISSION_KEYS if key in config}
            for config in (current, minimum)
        )
        for key in _PERMISSION_KEYS:
            merged.pop(key, None)
        merged.update(own)
        minimums = list(current.get("minimum_permissions") or ())
        if host != own and host not in minimums:
            minimums.append(host)
        if minimums:
            merged["minimum_permissions"] = minimums
    return merged


class PolicyEngine:
    """Executes policy plugins around handler execution."""

    def __init__(
        self,
        plugins: Optional[Sequence[PolicyPlugin]] = None,
        *,
        default_policies: Optional[Dict[str, Any]] = None,
        mandatory_policies: Optional[Dict[str, Any]] = None,
    ):
        self._plugins = list(plugins or [])
        self._default_policies = normalize_policies(default_policies)
        self._mandatory_policies = normalize_policies(mandatory_policies)

    @classmethod
    def with_defaults(
        cls,
        *,
        auth_policy: Optional[Callable[[Any, Any, Dict[str, Any]], None]] = None,
        auth_resolver: Optional[Callable[[Any, Any, Dict[str, Any]], None]] = None,
        auth_cleanup: Optional[Callable[[Any, Any, Dict[str, Any]], None]] = None,
        auth_scope: Optional[Callable[[Any, Any], AbstractAsyncContextManager[Any]]] = None,
        validation_policy: Optional[
            Callable[[Any, Dict[str, Any], Any, Dict[str, Any]], None]
        ] = None,
        events_policy: Optional[Callable[[str, Any, Any], None]] = None,
        rate_limit_policy: Optional[
            Callable[[Any, Any, Dict[str, Any]], Optional[Dict[str, str]]]
        ] = None,
        policy_plugins: Optional[Iterable[PolicyPlugin]] = None,
        default_policies: Optional[Dict[str, Any]] = None,
        mandatory_policies: Optional[Dict[str, Any]] = None,
        access: Access | None = None,
    ) -> "PolicyEngine":
        resolved_defaults = normalize_policies(default_policies)
        if events_policy is not None and "events" not in resolved_defaults:
            resolved_defaults["events"] = {"enabled": True}

        plugins: List[PolicyPlugin] = [
            AuthPolicyPlugin(
                checker=auth_policy,
                resolver=auth_resolver,
                cleanup=auth_cleanup,
                scope=auth_scope,
                access=access,
            ),
            RateLimitPolicyPlugin(limiter=rate_limit_policy),
            ValidationPolicyPlugin(validator=validation_policy),
        ]
        if policy_plugins:
            plugins.extend(policy_plugins)
        plugins.append(EventsPolicyPlugin(listener=events_policy))
        return cls(
            plugins,
            default_policies=resolved_defaults,
            mandatory_policies=mandatory_policies,
        )

    def identity_engine(self) -> "PolicyEngine":
        """Return an engine that runs only the identity plugins with the same policies."""

        engine = PolicyEngine([plugin for plugin in self._plugins if plugin.identity])
        engine._default_policies = self._default_policies
        engine._mandatory_policies = self._mandatory_policies
        return engine

    def connection_engine(self) -> "PolicyEngine":
        """Return an engine that identifies the caller of a connection.

        A connection sends many requests with the same headers, so this engine runs
        many times for one credential.
        """

        engine = self.identity_engine()
        engine._plugins = [plugin.for_connection() for plugin in engine._plugins]
        return engine

    def resolved_policies(
        self, route_spec: Any, policy_overrides: Optional[Dict[str, Any]] = None
    ) -> PolicyMap:
        """Return a detached normalized policy view for one effective route."""

        route_policies: Dict[str, Any] = {}
        try:
            route_policies = getattr(route_spec.options, "policies", {}) or {}
        except Exception:
            route_policies = {}
        resolved = merge_policy_maps(self._default_policies, normalize_policies(route_policies))
        if policy_overrides:
            resolved = merge_policy_maps(resolved, normalize_policies(dict(policy_overrides)))
        resolved = tighten_policies(resolved, self._mandatory_policies)
        return {name: _deep_clone(config) for name, config in resolved.items()}

    async def run_before_async(self, context: PolicyContext) -> Dict[str, str]:
        if context.route_spec is None:
            return dict(context.response_headers)
        policies = self.resolved_policies(context.route_spec, context.policy_overrides)
        headers = dict(context.response_headers)
        for plugin in self._plugins:
            config = policies.get(plugin.name)
            if not isinstance(config, dict):
                continue
            plugin_headers = await maybe_await(plugin.before(context, config)) or {}
            headers.update(plugin_headers)
            context.response_headers.update(plugin_headers)
        return headers

    async def run_after_async(self, context: PolicyContext) -> Dict[str, str]:
        if context.route_spec is None:
            return dict(context.response_headers)
        policies = self.resolved_policies(context.route_spec, context.policy_overrides)
        headers = dict(context.response_headers)
        for plugin in self._plugins:
            config = policies.get(plugin.name)
            if not isinstance(config, dict):
                continue
            plugin_headers = await maybe_await(plugin.after(context, config)) or {}
            headers.update(plugin_headers)
            context.response_headers.update(plugin_headers)
        return headers

    async def run_error_async(self, context: PolicyContext) -> Dict[str, str]:
        if context.route_spec is None:
            return dict(context.response_headers)
        policies = self.resolved_policies(context.route_spec, context.policy_overrides)
        headers = dict(context.response_headers)
        for plugin in self._plugins:
            config = policies.get(plugin.name)
            if not isinstance(config, dict):
                continue
            plugin_headers = await maybe_await(plugin.on_error(context, config)) or {}
            headers.update(plugin_headers)
            context.response_headers.update(plugin_headers)
        return headers

    async def run_finalize_async(self, context: PolicyContext) -> None:
        if context.route_spec is None:
            return
        policies = self.resolved_policies(context.route_spec, context.policy_overrides)
        first_error: BaseException | None = None
        for plugin in self._plugins:
            config = policies.get(plugin.name)
            if not isinstance(config, dict):
                continue
            try:
                await maybe_await(plugin.finalize(context, config))
            except BaseException as exc:
                if first_error is None:
                    first_error = exc
        if first_error is not None:
            raise first_error

    def run_before(self, context: PolicyContext) -> Dict[str, str]:
        return cast(Dict[str, str], run_coro_sync(self.run_before_async(context)))

    def run_after(self, context: PolicyContext) -> Dict[str, str]:
        return cast(Dict[str, str], run_coro_sync(self.run_after_async(context)))

    def run_error(self, context: PolicyContext) -> Dict[str, str]:
        return cast(Dict[str, str], run_coro_sync(self.run_error_async(context)))

    def run_finalize(self, context: PolicyContext) -> None:
        run_coro_sync(self.run_finalize_async(context))
