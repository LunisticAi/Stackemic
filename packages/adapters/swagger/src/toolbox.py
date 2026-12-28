"""Swagger adapter commands for a configured installed output."""

from __future__ import annotations

import webbrowser

from stackemic.tooling.toolbox.install import InstallContext


def _url(app: str, context: InstallContext, *, require_listener: bool) -> str:
    owner = context.require(app)
    outputs = [
        item
        for item in getattr(owner, "outputs", {}).values()
        if getattr(item, "adapter_name", None) == "swagger"
    ]
    if len(outputs) != 1:
        raise LookupError(f"Installed app '{app}' requires one Swagger adapter output.")
    metadata = outputs[0].metadata
    path = metadata.get("mount_path")
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Swagger mount path is invalid.")
    if not require_listener:
        return path
    listeners = context.asgi_listeners(app)
    if not listeners:
        raise LookupError("No running ASGI listener for Swagger docs.")
    listener = listeners[0]
    host, port = listener.get("host"), listener.get("port")
    if not isinstance(host, str) or not isinstance(port, int) or not 0 < port < 65536:
        raise ValueError("ASGI listener has invalid address.")
    host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}{path}"


def url(app: str, *, context: InstallContext) -> int:
    """Print configured Swagger docs URL or mount path."""
    print(_url(app, context, require_listener=False))
    return 0


def open(app: str, *, context: InstallContext) -> int:
    """Open running Swagger docs in a browser."""
    target = _url(app, context, require_listener=True)
    if not webbrowser.open(target):
        raise RuntimeError("No browser accepted the Swagger URL.")
    return 0


COMMANDS = {"url": url, "open": open}
