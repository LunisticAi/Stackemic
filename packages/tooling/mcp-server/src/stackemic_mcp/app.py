"""Sole Stackemic composition root for the developer MCP application."""

from __future__ import annotations

from pathlib import Path

from stackemic import Stackemic
from stackemic.adapters.fastmcp import FastMCPAdapter
from stackemic.databases import SQLite
from stackemic.version import __version__

from .domains import APP_STACKS, CONTROL_ENDPOINTS, DEVELOPER_ENDPOINTS
from .runtime import build_runtime_context


def create_app(
    project_root: Path | str,
    *,
    project_roots: tuple[Path | str, ...] = (),
    enable_runtime_control: bool = False,
) -> Stackemic:
    runtime = build_runtime_context(
        project_root,
        project_roots=project_roots,
        enable_runtime_control=enable_runtime_control,
    )
    app = Stackemic(
        "stackemic-developer",
        stacks=APP_STACKS,
        database=SQLite(),
        adapters=[FastMCPAdapter()],
        ctx=runtime.values,
        mode="prod",
        runtime_tools=None,
        request_timeout_seconds=120.0,
        request_logging=False,
        policy_defaults={"auth": {"enabled": False, "required": False}},
        project_root=runtime.project_root,
    )
    # Adapter runtime export is bound during application construction.
    app.fastmcp.server(  # type: ignore[attr-defined]
        "developer",
        endpoints=DEVELOPER_ENDPOINTS + (CONTROL_ENDPOINTS if enable_runtime_control else ()),
        access="public",
        transports=("in-process",),
        version=__version__,
    )
    return app


__all__ = ["create_app"]
