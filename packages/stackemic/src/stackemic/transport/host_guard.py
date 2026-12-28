"""One host rule for every route of the primary target."""

from __future__ import annotations

from fnmatch import fnmatchcase
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlsplit

from stackemic.runtime.http.public_origin import LOOPBACK_HOSTS
from stackemic.runtime.http.well_known import WELL_KNOWN_KINDS

HOST_CHECKED_KEY = "stackemic.host_checked"


class HostGuardMiddleware:
    """Refuse a request for a host that this application does not serve.

    The rule applies when ``public_origin`` or ``allowed_hosts`` is set, or when the
    server listens on a loopback address, so a web page cannot reach a local server
    through its own host name.
    """

    def __init__(self, app: Any, instance: Any) -> None:
        self.app = app
        self.instance = instance

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket") or scope.get(HOST_CHECKED_KEY):
            await self.app(scope, receive, send)
            return
        public_origin = self.instance.public_origin
        allowed_hosts = self.instance.allowed_hosts
        server = scope.get("server")
        server_host = str(server[0]) if server else ""
        enforced = bool(public_origin or allowed_hosts) or _is_loopback(server_host)
        if not enforced or self._has_own_policy(scope):
            await self.app(scope, receive, send)
            return
        accepted = {*LOOPBACK_HOSTS, *allowed_hosts}
        if _is_specified_address(server_host):
            accepted.add(server_host.lower())
        if public_origin:
            accepted.add(str(urlsplit(public_origin).hostname))
        host = _request_host(scope)
        if host and any(host == name or fnmatchcase(host, name) for name in accepted):
            scope[HOST_CHECKED_KEY] = True
            await self.app(scope, receive, send)
            return
        await _refuse(scope, send)

    def _has_own_policy(self, scope: dict[str, Any]) -> bool:
        paths = self.instance._own_host_policy_paths
        if not paths:
            return False
        path = str(scope.get("path") or "").removeprefix(str(scope.get("root_path") or ""))
        # The metadata of a mount follows the rule of the mount.
        for kind in WELL_KNOWN_KINDS:
            path = path.removeprefix(f"/.well-known/{kind}")
        return any(path == mount or path.startswith(mount + "/") for mount in paths)


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _is_specified_address(host: str) -> bool:
    try:
        return not ip_address(host).is_unspecified
    except ValueError:
        return False


def _request_host(scope: dict[str, Any]) -> str:
    """The lower-case host name of the ``Host`` header, without its port."""

    values = [value for name, value in scope.get("headers", ()) if name.lower() == b"host"]
    if len(values) != 1:
        return ""
    host = str(values[0].decode("latin-1")).strip().lower()
    if host.startswith("["):
        return host[1:].partition("]")[0]
    return host.partition(":")[0]


async def _refuse(scope: dict[str, Any], send: Any) -> None:
    if scope["type"] == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    body = b"Misdirected Request: this server does not serve the requested host."
    await send(
        {
            "type": "http.response.start",
            "status": 421,
            "headers": [
                (b"content-type", b"text/plain; charset=utf-8"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


__all__ = ["HostGuardMiddleware"]
