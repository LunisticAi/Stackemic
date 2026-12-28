"""The one endpoint selection that the CLI and the MCP server share."""

from __future__ import annotations

ENDPOINTS = [
    {
        "User.register": {
            "name": "users.register",
            "arguments": {"name": {"name": "person"}},
        },
    },
    {
        "User.identity": {
            "name": "users.identity",
            "arguments": {"name": {"name": "person"}},
        },
    },
]
