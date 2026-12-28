"""External FastMCP adapter package."""

from __future__ import annotations

from typing import TYPE_CHECKING

from stackemic._lazy_exports import lazy_exports

from .internal.mcp_sdk import load_installed_mcp_sdk

if TYPE_CHECKING:
    from .adapter import FastMCPAdapter
    from .content import MCPToolContentPolicy
    from .errors import MCPInvocationError
    from .plugins import MCPIngestPlugin
    from .projection.names import MCPNameWarning
    from .runtime.publication import OAuthIssuer
    from .runtime.state import MCPSessionState

load_installed_mcp_sdk()

_EXPORTS = {
    "FastMCPAdapter": ".adapter:FastMCPAdapter",
    "MCPToolContentPolicy": ".content:MCPToolContentPolicy",
    "MCPInvocationError": ".errors:MCPInvocationError",
    "MCPNameWarning": ".projection.names:MCPNameWarning",
    "MCPIngestPlugin": ".plugins:MCPIngestPlugin",
    "MCPSessionState": ".runtime.state:MCPSessionState",
    "OAuthIssuer": ".runtime.publication:OAuthIssuer",
}

__all__ = [
    "FastMCPAdapter",
    "MCPToolContentPolicy",
    "MCPIngestPlugin",
    "MCPInvocationError",
    "MCPNameWarning",
    "MCPSessionState",
    "OAuthIssuer",
]

__getattr__, __dir__ = lazy_exports(__name__, _EXPORTS)
