"""Mounting of one adapter application on an ASGI host."""

from __future__ import annotations

from typing import Any

from ...runtime.http.middleware import apply_cors
from ...transport.host_guard import HostGuardMiddleware
from ...transport.public_origin import public_base_url, root_public_origin
from ...transport.well_known import WellKnownMiddleware


class MountRoot:
    """The path of a mount without its final slash: it serves the mounted app, not a redirect."""

    def __init__(self, path: str, app: Any) -> None:
        self.path = path
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        root = str(scope.get("root_path") or "")
        mounted = root + self.path
        path = mounted + "/"
        await self.app(
            {
                **scope,
                "app_root_path": scope.get("app_root_path", root),
                "root_path": mounted,
                "path": path,
                "raw_path": path.encode("utf-8"),
            },
            receive,
            send,
        )


def mount_application(host: Any, path: str, app: Any) -> None:
    """Mount ``app`` on ``host`` so that ``path`` and ``path/`` both reach it."""
    exact = "/" + path.strip("/")
    add_route = getattr(host, "add_route", None)
    if exact != "/" and callable(add_route):
        add_route(exact, MountRoot(exact, app), include_in_schema=False)
    host.mount(path, app)


__all__ = [
    "HostGuardMiddleware",
    "MountRoot",
    "WellKnownMiddleware",
    "apply_cors",
    "mount_application",
    "public_base_url",
    "root_public_origin",
]
