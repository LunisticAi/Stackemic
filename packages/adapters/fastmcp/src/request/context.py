"""Request-scoped MCP context exposed to Stackemic endpoints."""

from __future__ import annotations

from typing import Any, cast

from stackemic.core.context.values import Ctx, to_ctx

from ..runtime.state import MCPSessionState
from .transport import mcp_request_state


class MCPWorkspacesManager:
    """Read-only view of the workspace roots carried by the current MCP request."""

    def __init__(self, workspace_paths: list[str]) -> None:
        self._workspace_paths = tuple(dict.fromkeys(workspace_paths))

    @property
    def enabled(self) -> bool:
        return bool(self._workspace_paths)

    def list(self) -> list[Ctx]:
        return [to_ctx({"workspace_path": path}) for path in self._workspace_paths]

    def current(self) -> Ctx | None:
        return self.get(self._workspace_paths[0]) if self._workspace_paths else None

    def get(self, workspace_path: str) -> Ctx | None:
        if workspace_path not in self._workspace_paths:
            return None
        return cast(Ctx, to_ctx({"workspace_path": workspace_path}))


def disabled_mcp_context(reason: str = "not_mcp_request") -> Ctx:
    return cast(
        Ctx,
        to_ctx(
            {
                "enabled": False,
                "reason": reason,
                "client_name": None,
                "client_id": None,
                "transport": None,
                "url": None,
                "state": {},
                "roots": [],
                "callable": {"kind": None, "name": None, "auth": None, "route_id": None},
                "session": {
                    "id": None,
                    "request_id": None,
                    "workspace_path": None,
                    "scope": "none",
                    "state": MCPSessionState.disabled(),
                },
                "headers": {},
                "metadata": {},
                "workspaces": MCPWorkspacesManager([]),
            },
        ),
    )


def build_mcp_ctx(
    mapping: Any,
    request_context: Any,
    current_workspace_path: str | None = None,
) -> Ctx:
    if mapping is None:
        return disabled_mcp_context()
    roots = [_serialize_root(root) for root in (getattr(request_context, "roots", ()) or ())]
    workspace_paths = (
        [current_workspace_path]
        if current_workspace_path is not None
        else [_root_workspace_path(root) for root in roots]
    )
    workspaces = MCPWorkspacesManager(workspace_paths)
    session_state = getattr(request_context, "session_state", None)
    if not isinstance(session_state, MCPSessionState):
        session_state = MCPSessionState.disabled(
            session_id=getattr(request_context, "session_id", None)
        )
    return cast(
        Ctx,
        to_ctx(
            {
                "enabled": True,
                "reason": None,
                "client_name": str(getattr(mapping, "server", "mcp") or "mcp"),
                "client_id": getattr(request_context, "client_id", None),
                "transport": str(getattr(request_context, "transport", None) or "mcp"),
                "url": str(getattr(request_context, "url", None) or "mcp://local"),
                "state": mcp_request_state(request_context),
                "roots": roots,
                "callable": {
                    "kind": str(getattr(mapping, "kind", "") or ""),
                    "name": str(getattr(mapping, "name", "") or ""),
                    "auth": str(getattr(mapping, "auth", "inherit") or "inherit"),
                    "route_id": str(getattr(getattr(mapping, "route_spec", None), "id", "") or ""),
                },
                "session": {
                    "id": getattr(request_context, "session_id", None),
                    "request_id": getattr(request_context, "request_id", None),
                    "workspace_path": current_workspace_path,
                    "scope": session_state.scope,
                    "state": session_state,
                },
                "headers": dict(getattr(request_context, "headers", {}) or {}),
                "metadata": {},
                "workspaces": workspaces,
            },
        ),
    )


def _serialize_root(root: Any) -> Any:
    if hasattr(root, "model_dump"):
        return root.model_dump(mode="json")
    if isinstance(root, dict):
        return dict(root)
    return root


def _root_workspace_path(root: Any) -> str:
    uri = root.get("uri") if isinstance(root, dict) else root
    return str(uri)


__all__ = [
    "MCPWorkspacesManager",
    "build_mcp_ctx",
    "disabled_mcp_context",
]
