"""Primary HTTP surface commands, shared by Starlette and FastAPI outputs."""

from __future__ import annotations

import json
from typing import Any

from stackemic.runtime.application_service import ApplicationRuntimeClient

from .install import InstallContext


def _primary(app: str, context: InstallContext) -> Any:
    owner = context.require(app)
    outputs = getattr(owner, "outputs", {})
    primary = [
        item
        for item in outputs.values()
        if getattr(item, "is_primary", False) and getattr(item, "kind", None) == "asgi"
    ]
    if len(primary) != 1 or primary[0].adapter_name not in {"starlette", "fastapi"}:
        raise LookupError(f"Installed app '{app}' has no primary Starlette or FastAPI output.")
    return primary[0]


def serve(app: str, *, context: InstallContext, host: str = "127.0.0.1", port: int = 8000) -> int:
    """Run the installed application's primary ASGI listener."""
    _primary(app, context)
    if not 0 < port < 65536:
        raise ValueError("HTTP port must be between 1 and 65535.")
    from stackemic.adapters.asgi.launcher import main

    return main(["--app", app, "--host", host, "--port", str(port)])


def routes(app: str, *, context: InstallContext) -> int:
    """Print routes published by the primary HTTP adapter."""
    primary = _primary(app, context)
    result = [
        {
            "method": item.metadata.get("http_method"),
            "path": item.metadata.get("path"),
            "name": item.name,
        }
        for item in primary.projection.routes
        if item.visible
    ]
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


def check(app: str, *, context: InstallContext) -> int:
    """Check installed HTTP startup and runtime readiness."""
    _primary(app, context)
    ready = ApplicationRuntimeClient(app_name=app).ensure_running()
    if ready.get("status") != "ready":
        raise RuntimeError(f"Installed app '{app}' is not ready.")
    print(f"{app}: ready")
    return 0


COMMANDS = {"serve": serve, "routes": routes, "check": check}
