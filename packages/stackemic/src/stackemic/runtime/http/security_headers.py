"""The security headers that Stackemic sends on every HTTP response, and the plugin that adds them."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Callable, Optional

from stackemic.plugins.sdk import PluginContext, PluginContribution

# The fixed headers of every HTTP response. Stackemic owns this list: a dependency cannot add one.
BASE_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
    ("Permissions-Policy", "geolocation=(), microphone=(), camera=()"),
    ("X-Frame-Options", "DENY"),
)
HSTS_VALUE = "max-age=31536000; includeSubDomains"
DEFAULT_CONTENT_SECURITY_POLICY = "default-src 'self'; frame-ancestors 'none'; base-uri 'self'"
CROSS_ORIGIN_RESOURCE_POLICIES = ("same-origin", "same-site", "cross-origin")
CROSS_ORIGIN_OPENER_POLICIES = ("same-origin", "same-origin-allow-popups", "unsafe-none")


def _checked(option: str, value: Optional[str], allowed: tuple[str, ...]) -> Optional[str]:
    if value is not None and value not in allowed:
        raise ValueError(f"{option} must be one of {', '.join(allowed)}, or None; got {value!r}.")
    return value


class SecureHeadersMiddleware:
    """Add the security headers to each HTTP response that does not already set them."""

    def __init__(
        self,
        app: Callable,
        *,
        enable_hsts: bool = False,
        csp_policy: Optional[str] = None,
        cross_origin_resource_policy: Optional[str] = "same-origin",
        cross_origin_opener_policy: Optional[str] = "same-origin",
    ) -> None:
        self.app = app
        headers = list(BASE_HEADERS)
        coop = _checked(
            "cross_origin_opener_policy", cross_origin_opener_policy, CROSS_ORIGIN_OPENER_POLICIES
        )
        corp = _checked(
            "cross_origin_resource_policy",
            cross_origin_resource_policy,
            CROSS_ORIGIN_RESOURCE_POLICIES,
        )
        if coop is not None:
            headers.append(("Cross-Origin-Opener-Policy", coop))
        if corp is not None:
            headers.append(("Cross-Origin-Resource-Policy", corp))
        if csp_policy:
            headers.append(("Content-Security-Policy", csp_policy))
        if enable_hsts:
            headers.append(("Strict-Transport-Security", HSTS_VALUE))
        self._headers: tuple[tuple[bytes, bytes], ...] = tuple(
            (name.lower().encode("latin-1"), value.encode("latin-1")) for name, value in headers
        )

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable,
        send: Callable,
    ) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {bytes(name).lower() for name, _ in headers}
                headers.extend(
                    (name, value) for name, value in self._headers if name not in present
                )
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


_OPTIONS = (
    "enable_hsts",
    "csp_policy",
    "cross_origin_resource_policy",
    "cross_origin_opener_policy",
)


class SecureHeaders:
    """The `secure_headers` plugin. It is a default plugin; pass an instance to configure it.

    Without options, HSTS and the Stackemic Content-Security-Policy are on, and
    Cross-Origin-Resource-Policy is `cross-origin` when `cors` lists origins, else `same-origin`.
    """

    name = "secure_headers"

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.options = dict(options or {})
        for key in self.options:
            if key not in _OPTIONS:
                raise TypeError(
                    f"SecureHeaders got an unknown option {key!r}; options: {', '.join(_OPTIONS)}."
                )
        if "cross_origin_resource_policy" in self.options:
            _checked(
                "cross_origin_resource_policy",
                self.options["cross_origin_resource_policy"],
                CROSS_ORIGIN_RESOURCE_POLICIES,
            )
        if "cross_origin_opener_policy" in self.options:
            _checked(
                "cross_origin_opener_policy",
                self.options["cross_origin_opener_policy"],
                CROSS_ORIGIN_OPENER_POLICIES,
            )

    def build(self, ctx: PluginContext) -> PluginContribution:
        cors = getattr(ctx.app, "cors", None)
        allows_origins = isinstance(cors, Mapping) and bool(cors.get("allow_origins"))
        options: dict[str, Any] = {
            "enable_hsts": True,
            "csp_policy": DEFAULT_CONTENT_SECURITY_POLICY,
            "cross_origin_opener_policy": "same-origin",
            "cross_origin_resource_policy": "cross-origin" if allows_origins else "same-origin",
            **self.options,
        }
        return PluginContribution(middlewares=((SecureHeadersMiddleware, options),))


__all__ = [
    "DEFAULT_CONTENT_SECURITY_POLICY",
    "HSTS_VALUE",
    "SecureHeaders",
    "SecureHeadersMiddleware",
]
