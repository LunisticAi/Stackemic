"""Authentication policy plugin and identity requirements."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from copy import copy
from typing import Any, Callable, Dict, Optional

from stackemic.access import Access, allows
from stackemic.core.errors import PermissionDeniedError

from ..async_utils import maybe_await
from .contracts import PolicyContext, PolicyPlugin
from .normalize import _is_enabled


def auth_policy_requires_identity(config: Dict[str, Any] | None) -> bool:
    """Return whether normalized auth policy configuration requires a principal."""

    if not isinstance(config, dict) or not _is_enabled(config, default=True):
        return False
    return bool(config.get("required", config.get("enabled", False))) or bool(
        config.get("permissions")
    )


def _extract_user(request: Any) -> Any:
    if request is None:
        return None
    state = getattr(request, "state", None)
    if state is not None and hasattr(state, "user"):
        return getattr(state, "user")
    return None


class AuthPolicyPlugin(PolicyPlugin):
    name = "auth"
    identity = True

    def __init__(
        self,
        checker: Optional[Callable[[Any, Any, Dict[str, Any]], None]] = None,
        resolver: Optional[Callable[[Any, Any, Dict[str, Any]], None]] = None,
        cleanup: Optional[Callable[[Any, Any, Dict[str, Any]], None]] = None,
        scope: Optional[Callable[[Any, Any], AbstractAsyncContextManager[Any]]] = None,
        access: Access | None = None,
    ):
        self._access = access or Access()
        self._checker = checker
        self._resolver = resolver
        self._cleanup = cleanup
        # Principal resolution and the permission check read the user row.
        # The scope gives them a database session when admission runs before one exists.
        self._scope = scope
        self._connection = False

    def for_connection(self) -> "AuthPolicyPlugin":
        """Identify the caller, and leave the application policy to each call.

        The policy can hold state, such as a list of used assertions, and a connection
        repeats its headers on every request. It runs here only when no identity
        provider found a user, because it can then be the one that identifies the caller.
        """

        plugin = copy(self)
        plugin._connection = True
        return plugin

    def before(
        self, context: PolicyContext, config: Dict[str, Any]
    ) -> Optional[Dict[str, str]] | Any:
        if not _is_enabled(config, default=True):
            return None
        context.lifecycle_state[self._state_key()] = {
            "started": True,
            "finalized": False,
        }

        async def _run() -> None:
            if self._resolver is not None:
                await maybe_await(self._resolver(context.route_spec, context.request, config))
                if self._connection and _extract_user(context.request) is not None:
                    return None

            if self._checker is not None:
                # Without an identity provider, the checker is the only authority.
                checker_result = await maybe_await(
                    self._checker(context.route_spec, context.request, config)
                )
                # ``False`` means that an identity provider exists: the check below decides.
                if checker_result is not False and _extract_user(context.request) is None:
                    return None

            self._authorize(_extract_user(context.request), config)

        if self._resolver is None and self._checker is None:
            self._authorize(_extract_user(context.request), config)
            return None

        if self._scope is None:
            return _run()
        return self._run_in_scope(context, _run)

    def _authorize(self, user: Any, config: Dict[str, Any]) -> None:
        """The one route decision, for every transport."""

        permissions = config.get("permissions") or []
        required = bool(config.get("required", config.get("enabled", False))) or bool(permissions)
        if user is None:
            if required:
                raise PermissionDeniedError("Authentication required")
            return
        if bool(getattr(user, "is_superuser", False)) or not permissions:
            return
        held = self._access.permissions_of(user)
        for requirement in (config, *(config.get("minimum_permissions") or ())):
            names = requirement["permissions"]
            require_all = bool(requirement.get("require_all_permissions", False))
            if not allows(held, names, require_all=require_all):
                raise PermissionDeniedError(f"Missing required permission(s): {names}")

    async def _run_in_scope(self, context: PolicyContext, run: Callable[[], Any]) -> None:
        assert self._scope is not None
        async with self._scope(context.route_spec, context.request):
            await run()

    def after(
        self, context: PolicyContext, config: Dict[str, Any]
    ) -> Optional[Dict[str, str]] | Any:
        return self._finalize(context, config)

    def on_error(
        self, context: PolicyContext, config: Dict[str, Any]
    ) -> Optional[Dict[str, str]] | Any:
        return self._finalize(context, config)

    def finalize(self, context: PolicyContext, config: Dict[str, Any]) -> Any:
        return self._finalize(context, config)

    def _state_key(self) -> str:
        return f"auth:{id(self)}"

    def _finalize(self, context: PolicyContext, config: Dict[str, Any]) -> Any:
        state = context.lifecycle_state.get(self._state_key())
        if not isinstance(state, dict) or not state.get("started") or state.get("finalized"):
            return None
        state["finalized"] = True
        if self._cleanup is not None:
            return self._cleanup(context.route_spec, context.request, config)
        return None
