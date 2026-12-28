"""Portable MCP component names.

MCP clients and model APIs refuse names that the MCP specification allows. Stackemic
publishes each tool and prompt under a name that passes the strictest common rule:

- Anthropic, OpenAI, Antigravity, Claude Code, and Codex accept a full tool name that
  matches ``^[a-zA-Z0-9_-]{1,64}$``. A dot fails.
- Gemini accepts a function name that starts with a letter or an underscore.
- Bedrock with Nova models refuses a hyphen.
- Claude Code and Codex publish ``mcp__<server key>__<tool>``, and Cursor limits the
  server name plus the tool name to 60 characters.

A Stackemic MCP name is snake_case that starts with a letter and has at most
``MCP_NAME_MAX_LENGTH`` characters. A server key has at most
``MCP_SERVER_KEY_MAX_LENGTH`` characters and no dot, so that
``mcp__`` + 25 + ``__`` + 32 = 64.
"""

from __future__ import annotations

import re
from typing import Any

from .endpoint_metadata import _LOGICAL_NAME

MCP_NAME_MAX_LENGTH = 32
MCP_SERVER_KEY_MAX_LENGTH = 25

_PORTABLE_NAME = re.compile(r"[a-z][a-z0-9_]*")
_SEPARATOR = re.compile(r"[.-]")


class MCPNameWarning(UserWarning):
    """A published MCP name or server key that some MCP clients refuse."""


def _snake_token(value: Any) -> str:
    text = re.sub(r"[^0-9A-Za-z]+", "_", str(value or "")).strip("_").lower()
    text = re.sub(r"_+", "_", text)
    return text or "route"


def mcp_name(owner: Any, method_name: Any, explicit: str | None = None) -> str:
    """The published MCP name of one endpoint.

    The default is ``<owner>_<method>`` in snake_case. An explicit logical name keeps its
    words: each dot and hyphen becomes an underscore, so ``users.identity`` (the CLI command
    ``users identity``) is the MCP tool ``users_identity``.
    """

    if explicit is None:
        return f"{_snake_token(owner)}_{_snake_token(method_name)}"
    if not isinstance(explicit, str) or _LOGICAL_NAME.fullmatch(explicit) is None:
        raise ValueError(
            "MCP name must be a lowercase logical name of letters, digits, underscores, "
            "and hyphens, with dots only between words"
        )
    return _SEPARATOR.sub("_", explicit)


def mcp_name_problem(name: str) -> str | None:
    """Why some MCP clients refuse ``name``, or ``None`` when every common client accepts it."""

    if _PORTABLE_NAME.fullmatch(name) is None:
        return (
            f"MCP name '{name}' does not start with a lowercase letter. Gemini-based clients "
            "refuse a function name that starts with a digit. Give the endpoint a name that "
            "starts with a letter."
        )
    if len(name) > MCP_NAME_MAX_LENGTH:
        return (
            f"MCP name '{name}' has {len(name)} characters, more than {MCP_NAME_MAX_LENGTH}. "
            "Clients add the prefix 'mcp__<server key>__', and some refuse a full name longer "
            "than 64 characters. Give the endpoint a shorter name."
        )
    return None


def mcp_server_key_problem(key: str) -> str | None:
    """Why some MCP clients refuse tools under the server key ``key``, or ``None``."""

    if "." in key:
        return (
            f"MCP server key '{key}' contains a dot. Clients put the key in each tool name, "
            "and some refuse a tool name with a dot. Use a server name without a dot."
        )
    if len(key) > MCP_SERVER_KEY_MAX_LENGTH:
        return (
            f"MCP server key '{key}' has {len(key)} characters, more than "
            f"{MCP_SERVER_KEY_MAX_LENGTH}. Clients put the key in each tool name, and some "
            "refuse a tool name longer than 64 characters. Use a shorter app or server name."
        )
    return None


__all__ = [
    "MCP_NAME_MAX_LENGTH",
    "MCP_SERVER_KEY_MAX_LENGTH",
    "MCPNameWarning",
    "mcp_name",
    "mcp_name_problem",
    "mcp_server_key_problem",
]
