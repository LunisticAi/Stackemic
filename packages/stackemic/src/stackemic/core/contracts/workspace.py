"""Request headers that carry the client workspace path."""

from __future__ import annotations

DEFAULT_WORKSPACE_PATH_HEADER = "x-stackemic-default-workspace-path"
"""Workspace path that the runtime client adds to every MCP request it forwards."""

CALLER_WORKSPACE_PATH_HEADERS: tuple[str, ...] = (
    "x-stackemic-workspace-path",
    "x-mcp-workspace-path",
)
"""Workspace path headers that a caller may send to select its workspace."""

WORKSPACE_PATH_HEADERS: tuple[str, ...] = (
    DEFAULT_WORKSPACE_PATH_HEADER,
    *CALLER_WORKSPACE_PATH_HEADERS,
)
"""Every header that carries routing data and no credential."""


class _RuntimeBridgeMarker:
    """Unforgeable request-state value of a token-verified runtime bridge request."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "RUNTIME_BRIDGE"


RUNTIME_BRIDGE_STATE_KEY = "stackemic_runtime_bridge"
"""Request-state key that marks a request of the local runtime bridge."""

RUNTIME_BRIDGE = _RuntimeBridgeMarker()
"""The only value of ``RUNTIME_BRIDGE_STATE_KEY`` that marks a bridge request.

The application runtime sets it after it verifies the runtime token on its private
MCP mount, which the installed stdio launcher uses. Such a request carries the
workspace of a local stdio client, so it keeps stdio workspace semantics. A value
from a header or JSON payload can never be this object.
"""
