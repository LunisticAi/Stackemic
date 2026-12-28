"""How one named server is published over HTTP, and who may connect to it."""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from stackemic.errors import StackemicError

from ..request.transport import build_mcp_transport_request
from .body_limit import MiddlewareSpec

WELL_KNOWN_KINDS = (
    "oauth-protected-resource",
    "oauth-authorization-server",
    "openid-configuration",
)


@dataclass(frozen=True)
class OAuthIssuer:
    """One external identity provider that signs the access tokens of a server.

    The audience of a token is the public URL of the server, unless ``audience`` names
    another one. Needs ``Stackemic(public_origin=...)``.
    """

    issuer: str
    jwks_uri: str
    algorithm: str = "RS256"
    required_scopes: Sequence[str] = ()
    audience: str | Sequence[str] | None = None

    def __post_init__(self) -> None:
        if str(self.algorithm).upper().startswith("HS"):
            raise ValueError(
                f"OAuthIssuer algorithm '{self.algorithm}' uses a shared secret. Use an "
                "algorithm with a public key, such as RS256 or ES256."
            )
        for name, url in (("issuer", self.issuer), ("jwks_uri", self.jwks_uri)):
            parts = urlsplit(str(url))
            loopback = parts.hostname in {"localhost", "127.0.0.1", "::1"}
            if not parts.hostname or not (
                parts.scheme == "https" or (parts.scheme == "http" and loopback)
            ):
                raise ValueError(f"OAuthIssuer {name} '{url}' must be an https URL.")

    def provider(self, base_url: str, audience: Sequence[str]) -> Any:
        """The FastMCP provider of the server at ``base_url``."""

        from fastmcp.server.auth import RemoteAuthProvider
        from fastmcp.server.auth.providers.jwt import JWTVerifier

        accepted = self.audience
        if accepted is None:
            accepted = list(audience)
        elif not isinstance(accepted, str):
            accepted = list(accepted)
        verifier = JWTVerifier(
            jwks_uri=self.jwks_uri,
            issuer=self.issuer,
            algorithm=self.algorithm,
            required_scopes=list(self.required_scopes),
            audience=accepted,
        )
        return RemoteAuthProvider(
            token_verifier=verifier,
            authorization_servers=[self.issuer],
            base_url=base_url,
        )


def verifies_any_audience(auth: Any) -> bool:
    """Whether ``auth`` is a JWT check that accepts a token made for another service."""

    from fastmcp.server.auth.providers.jwt import JWTVerifier

    verifier = getattr(auth, "token_verifier", auth)
    return isinstance(verifier, JWTVerifier) and not verifier.audience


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
        mount_paths: tuple[str, ...],
        mappings: Callable[[], tuple[Any, ...]],
        http_options: Mapping[str, Any],
    ) -> None:
        self.owner = owner
        self.name = name
        self.access = access
        self.auth = auth
        self.mount_paths = mount_paths
        self.mappings = mappings
        self.http_options = http_options
        self._providers: dict[str, tuple[Any, tuple[Any, ...]]] = {}

    def validate(self, server_path: str, target: Any) -> None:
        """Refuse an auth provider whose metadata this application cannot publish."""

        base_url = getattr(self.auth, "base_url", None)
        origin = getattr(self.owner, "public_origin", None)
        if base_url is None and not isinstance(self.auth, OAuthIssuer):
            return
        if base_url is not None and (
            not urlsplit(str(base_url)).path.rstrip("/").endswith(server_path)
            or (origin is not None and _origin_of(str(base_url)) != origin)
        ):
            raise ValueError(
                f"MCP server '{self.name}' auth base_url '{base_url}' is not the address of the "
                f"server. Use {origin or '<public origin>'}{server_path}."
            )
        taken = {str(getattr(route, "path", "")) for route in getattr(target, "routes", ())}
        for path in self.mount_paths:
            for kind in WELL_KNOWN_KINDS:
                if f"/.well-known/{kind}{path}" in taken:
                    raise ValueError(
                        f"MCP server '{self.name}' publishes /.well-known/{kind}{path}, which "
                        "is already a route of the application."
                    )

    def provider_for(self, public_path: str) -> tuple[Any, tuple[Any, ...]]:
        """The auth provider of one public path, with its routes.

        A copy, so the object of the caller never changes: its resource is this path.
        """

        cached = self._providers.get(public_path)
        if cached is None:
            if isinstance(self.auth, OAuthIssuer):
                provider = self._issuer_provider(public_path)
            else:
                provider = copy.copy(self.auth)
            base_url = getattr(provider, "base_url", None)
            if base_url is not None:
                from pydantic import AnyHttpUrl

                origin = getattr(self.owner, "public_origin", None) or _origin_of(str(base_url))
                provider.resource_base_url = AnyHttpUrl(origin)
            routes = tuple(provider.get_routes(mcp_path=public_path))
            cached = self._providers[public_path] = (provider, routes)
        return cached

    def _issuer_provider(self, public_path: str) -> Any:
        """A provider whose audience is every public URL of this server."""

        # A preserved application is served below the mount paths of its parents.
        local = next(
            path
            for path in sorted(self.mount_paths, key=len, reverse=True)
            if public_path.endswith(path)
        )
        prefix = public_path[: -len(local)]
        base = str(self.owner.public_origin) + prefix
        return self.auth.provider(
            base + self.mount_paths[0], [base + path for path in self.mount_paths]
        )

    def well_known(self, kind: str, local_path: str, public_path: str) -> Any:
        """The metadata app for one resource path of this server, or ``None``."""

        if self.auth is None or local_path not in self.mount_paths:
            return None
        _provider, routes = self.provider_for(public_path)
        by_path = {str(getattr(route, "path", "")): route for route in routes}
        exact = f"/.well-known/{kind}{public_path}"
        route = by_path.get(exact) or by_path.get(f"/.well-known/{kind}")
        if route is None:
            return None
        return _at(route.app, str(route.path))

    def gate(self, app: Any) -> Any:
        """Return the public form of one transport app. The private mount keeps ``app``."""

        gated: Any
        if self.auth is not None:
            gated = self._guarded(ProviderGate(app, self))
        elif self.access == "required":
            gated = PolicyGate(app, self)
        else:
            return app
        return GatedApp(gated, app)

    def _guarded(self, gate: Any) -> Any:
        """Give the provider routes the Host and Origin rule of the server."""

        from fastmcp.server.http import HostOriginGuardMiddleware

        protection = self.http_options["host_origin_protection"]
        if protection is False:
            return gate
        return HostOriginGuardMiddleware(
            gate,
            allowed_hosts=self.http_options.get("allowed_hosts"),
            allowed_origins=self.http_options.get("allowed_origins"),
            mode="strict" if protection is True else "auto",
        )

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
        routes: dict[tuple[Any, Any], Any] = {}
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
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        try:
            admitted = await self.publication.admits(scope)
        except StackemicError as error:
            if error.status != 503:
                raise
            # The credential is neither accepted nor refused: the client can try again.
            await _answer(send, 503, getattr(error, "headers", None))
            return
        if admitted:
            await self.app(scope, receive, send)
            return
        challenge = "Bearer"
        if any(
            name.lower() == b"authorization" and value[:7].lower() == b"bearer "
            for name, value in scope.get("headers", ())
        ):
            challenge = 'Bearer error="invalid_token"'
        await _answer(send, 401, {"WWW-Authenticate": challenge})


class ProviderGate:
    """The check of an auth provider, bound to the public path of the request."""

    def __init__(self, app: Any, publication: ServerPublication) -> None:
        self.app = app
        self.publication = publication
        self._gates: dict[str, Any] = {}

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        public_path = _public_path(scope)
        gate = self._gates.get(public_path)
        if gate is None:
            provider, routes = self.publication.provider_for(public_path)
            gate = self._gates[public_path] = _provider_gate(
                self.app, provider, routes, public_path
            )
        await gate(scope, receive, send)


class GatedApp:
    """A transport app behind its gate, with the lifespan of the app."""

    def __init__(self, gated: Any, inner: Any) -> None:
        self.gated = gated
        self.lifespan_owner = inner

    def lifespan(self, _app: Any) -> Any:
        return self.lifespan_owner.lifespan(self.lifespan_owner)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        await self.gated(scope, receive, send)


def _provider_gate(app: Any, provider: Any, routes: tuple[Any, ...], public_path: str) -> Any:
    from fastmcp.server.auth.middleware import RequireAuthMiddleware
    from mcp.server.auth.routes import build_resource_metadata_url
    from pydantic import AnyHttpUrl
    from starlette.routing import Router

    metadata_url = None
    resource_base = getattr(provider, "resource_base_url", None)
    if resource_base is not None:
        url = build_resource_metadata_url(AnyHttpUrl(str(resource_base).rstrip("/") + public_path))
        if any(getattr(route, "path", None) == url.path for route in routes):
            metadata_url = url
    gated: Any = RequireAuthMiddleware(
        app, provider.required_scopes, metadata_url, provider.challenge_scopes
    )
    for entry in reversed(provider.get_middleware()):
        cls, args, kwargs = entry
        gated = cls(gated, *args, **kwargs)
    operational = [
        route for route in routes if not str(getattr(route, "path", "")).startswith("/.well-known/")
    ]
    if not operational:
        return gated
    return Router(routes=operational, default=gated, redirect_slashes=False)


async def _answer(send: Any, status: int, headers: Mapping[str, str] | None) -> None:
    """Answer without a body."""

    named = [
        (name.lower().encode("latin-1"), value.encode("latin-1"))
        for name, value in (headers or {}).items()
    ]
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-length", b"0"), *named],
        }
    )
    await send({"type": "http.response.body", "body": b""})


def _public_path(scope: Mapping[str, Any]) -> str:
    """The path of the mount as a client sees it, without a final slash."""

    root_path = str(scope.get("root_path") or "")
    return root_path.removeprefix(str(scope.get("app_root_path") or "")).rstrip("/")


def _origin_of(url: str) -> str:
    parts = urlsplit(url)
    default = {"http": 80, "https": 443}.get(parts.scheme)
    host = str(parts.hostname or "")
    netloc = f"[{host}]" if ":" in host else host
    if parts.port is not None and parts.port != default:
        netloc = f"{netloc}:{parts.port}"
    return f"{parts.scheme}://{netloc}"


def _at(app: Any, path: str) -> Any:
    """Give a provider route the path that it was registered with."""

    async def serve(scope: dict[str, Any], receive: Any, send: Any) -> None:
        await app({**scope, "path": path, "raw_path": path.encode("utf-8")}, receive, send)

    return serve


__all__ = [
    "GatedApp",
    "OAuthIssuer",
    "PolicyGate",
    "ProviderGate",
    "ServerPublication",
    "verifies_any_audience",
]
