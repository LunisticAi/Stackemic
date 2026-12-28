"""Serve the well-known metadata of an application and of its preserved children."""

from __future__ import annotations

from typing import Any

WELL_KNOWN_KINDS = (
    "oauth-protected-resource",
    "oauth-authorization-server",
    "openid-configuration",
)


class WellKnownMiddleware:
    """Answer ``/.well-known/<kind>/<resource path>`` when a resolver knows the resource."""

    def __init__(self, app: Any, instance: Any) -> None:
        self.app = app
        self.instance = instance

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            path = str(scope.get("path") or "").removeprefix(str(scope.get("root_path") or ""))
            _, marker, rest = path.partition("/.well-known/")
            kind, _, resource = rest.partition("/")
            if marker and path.startswith(marker) and kind in WELL_KNOWN_KINDS and resource:
                resource = "/" + resource.rstrip("/")
                target = _resolve(self.instance, kind, resource, resource)
                if target is not None:
                    await target(scope, receive, send)
                    return
        await self.app(scope, receive, send)


def _resolve(instance: Any, kind: str, local_path: str, public_path: str) -> Any:
    for resolver in getattr(instance, "_well_known_resolvers", ()):
        target = resolver(kind, local_path, public_path)
        if target is not None:
            return target
    for handle in getattr(instance, "apps", {}).values():
        mount_path = str(handle.mount_path or "").rstrip("/")
        if handle.mode == "preserve" and local_path.startswith(mount_path + "/"):
            return _resolve(handle.source, kind, local_path[len(mount_path) :], public_path)
    return None


__all__ = ["WELL_KNOWN_KINDS", "WellKnownMiddleware"]
