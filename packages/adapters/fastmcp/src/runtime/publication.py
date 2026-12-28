"""How one named server is published over HTTP, and who may connect to it."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ..request.transport import build_mcp_transport_request
from .body_limit import MiddlewareSpec


class ServerPublication:
    """The connection rule of one server.

    With an auth provider, the provider decides at the connection. With
    ``access="required"`` and no provider, the identity policies of the application
    decide. Other servers have no gate, and the endpoint policies always run after it.
    """

    def __init__(
        self,
        *,
        owner: Any,
        name: str,
        access: str,
        auth: Any,
        mappings: Callable[[], tuple[Any, ...]],
    ) -> None:
        self.owner = owner
        self.name = name
        self.access = access
        self.auth = auth
        self.mappings = mappings

    def gate(self, app: Any) -> Any:
        """Return the public form of one transport app. The private mount keeps ``app``."""

        if self.auth is not None:
            gated = _provider_gate(app, self.auth)
        elif self.access == "required":
            gated = PolicyGate(app, self)
        else:
            return app
        return GatedApp(gated, app)

    def native_middleware(self) -> MiddlewareSpec | None:
        """The gate of a native launch. An auth provider already protects those."""

        if self.auth is None and self.access == "required":
            return MiddlewareSpec(PolicyGate, publication=self)
        return None

    async def admits(self, scope: Mapping[str, Any]) -> bool:
        headers = {
            name.decode("latin-1").lower(): value.decode("latin-1")
            for name, value in scope.get("headers", ())
        }
        executor = getattr(self.owner, "_executor", None)
        if executor is None:
            return False
        routes = {}
        for mapping in self.mappings():
            if mapping.enabled:
                route = mapping.route_spec
                routes.setdefault((route.stack_scope_id, route.application_id), route)
        for route in routes.values():
            request = build_mcp_transport_request(headers=headers, client=scope.get("client"))
            if await executor.admits_identity(route, request):
                return True
        return False


class PolicyGate:
    """Refuse a connection whose credential the identity policies do not accept."""

    def __init__(self, app: Any, publication: ServerPublication) -> None:
        self.app = app
        self.publication = publication

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http" or await self.publication.admits(scope):
            await self.app(scope, receive, send)
            return
        challenge = b"Bearer"
        if any(
            name.lower() == b"authorization" and value[:7].lower() == b"bearer "
            for name, value in scope.get("headers", ())
        ):
            challenge = b'Bearer error="invalid_token"'
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [(b"content-length", b"0"), (b"www-authenticate", challenge)],
            }
        )
        await send({"type": "http.response.body", "body": b""})


class GatedApp:
    """A transport app behind its gate, with the lifespan of the app."""

    def __init__(self, gated: Any, inner: Any) -> None:
        self.gated = gated
        self.lifespan_owner = inner

    def lifespan(self, _app: Any) -> Any:
        return self.lifespan_owner.lifespan(self.lifespan_owner)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        await self.gated(scope, receive, send)


def _provider_gate(app: Any, provider: Any) -> Any:
    from fastmcp.server.auth.middleware import RequireAuthMiddleware
    from starlette.routing import Router

    gated: Any = RequireAuthMiddleware(
        app, provider.required_scopes, None, provider.challenge_scopes
    )
    for entry in reversed(provider.get_middleware()):
        cls, args, kwargs = entry
        gated = cls(gated, *args, **kwargs)
    operational = [
        route
        for route in provider.get_routes(mcp_path="/")
        if not str(getattr(route, "path", "")).startswith("/.well-known/")
    ]
    if not operational:
        return gated
    return Router(routes=operational, default=gated, redirect_slashes=False)


__all__ = ["GatedApp", "PolicyGate", "ServerPublication"]
