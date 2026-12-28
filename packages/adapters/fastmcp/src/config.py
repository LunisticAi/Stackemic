"""Private, immutable transport settings for one authored FastMCP server."""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any


@dataclass(frozen=True, init=False)
class _ServerTransportConfig:
    mount: str
    transports: tuple[str, ...]
    workspace_roots: tuple[str, ...]
    host: str | None
    port: int | None
    show_banner: bool | None
    http_options: Mapping[str, Any]
    http_app_options: Mapping[str, Any]
    stdio_options: Mapping[str, Any]

    def __init__(
        self,
        *,
        mount: str = "/mcp",
        transports: tuple[str, ...] = ("in-process", "streamable-http", "sse", "stdio"),
        workspace_roots: tuple[str, ...] = (),
        host: str | None = None,
        port: int | None = None,
        show_banner: bool | None = None,
        http_options: Mapping[str, Any] | None = None,
        http_app_options: Mapping[str, Any] | None = None,
        stdio_options: Mapping[str, Any] | None = None,
    ) -> None:
        object.__setattr__(self, "mount", normalize_mount(mount))
        object.__setattr__(self, "transports", normalize_transports(transports))
        object.__setattr__(self, "workspace_roots", normalize_workspace_roots(workspace_roots))
        object.__setattr__(self, "host", normalize_host(host))
        object.__setattr__(self, "port", normalize_port(port))
        if show_banner is not None and not isinstance(show_banner, bool):
            raise TypeError("FastMCP server show_banner must be a boolean or None.")
        object.__setattr__(self, "show_banner", show_banner)
        for field, value, allowed, reserved in (
            (
                "http_options",
                http_options,
                _http_run_option_names(),
                {"show_banner", "transport", "host", "port"},
            ),
            ("http_app_options", http_app_options, _http_app_option_names(), {"path", "transport"}),
            ("stdio_options", stdio_options, _stdio_option_names(), {"show_banner"}),
        ):
            object.__setattr__(
                self,
                field,
                normalize_native_options(
                    f"FastMCP server {field}", value, allowed=allowed, reserved=reserved
                ),
            )


def normalize_workspace_roots(workspace_roots: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(workspace_roots, (tuple, list)):
        raise TypeError("FastMCP server workspace_roots must be a tuple or list of paths.")
    normalized: list[str] = []
    for root in workspace_roots:
        if not isinstance(root, str):
            raise TypeError("FastMCP server workspace_roots entries must be strings.")
        if not Path(root).is_absolute():
            raise ValueError(f"FastMCP server workspace root {root!r} must be an absolute path.")
        normalized.append(str(Path(root)))
    return tuple(normalized)


def normalize_host(host: str | None) -> str | None:
    if host is None:
        return None
    if not isinstance(host, str):
        raise TypeError("FastMCP server host must be a string or None.")
    normalized = host.strip()
    if not normalized:
        raise ValueError("FastMCP server host must not be empty.")
    return normalized


def normalize_port(port: int | None) -> int | None:
    if port is None:
        return None
    if isinstance(port, bool) or not isinstance(port, int):
        raise TypeError("FastMCP server port must be an integer or None.")
    if not 0 <= port <= 65535:
        raise ValueError("FastMCP server port must be between 0 and 65535.")
    return port


def normalize_native_options(
    owner: str, options: Mapping[str, Any] | None, *, allowed: set[str], reserved: set[str]
) -> Mapping[str, Any]:
    if options is None:
        return MappingProxyType({})
    if not isinstance(options, Mapping):
        raise TypeError(f"{owner} must be a mapping.")
    conflict = sorted(set(options) & reserved)
    if conflict:
        raise ValueError(f"{owner} cannot replace framework-owned option(s): {', '.join(conflict)}")
    unknown = sorted(set(options) - allowed)
    if unknown:
        raise TypeError(f"{owner} contains unsupported option(s): {', '.join(unknown)}")
    return MappingProxyType(dict(options))


def _http_run_option_names() -> set[str]:
    from fastmcp import FastMCP

    return {
        p.name
        for p in inspect.signature(FastMCP.run_http_async).parameters.values()
        if p.name not in {"self", "show_banner", "transport"}
        and p.kind not in {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}
    }


def _http_app_option_names() -> set[str]:
    from fastmcp import FastMCP

    return {
        p.name
        for p in inspect.signature(FastMCP.http_app).parameters.values()
        if p.name not in {"self", "path", "transport"}
        and p.kind not in {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}
    }


def _stdio_option_names() -> set[str]:
    from fastmcp import FastMCP

    return {
        p.name
        for p in inspect.signature(FastMCP.run_stdio_async).parameters.values()
        if p.name not in {"self", "show_banner"}
        and p.kind not in {inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD}
    }


def normalize_mount(mount: str) -> str:
    if not isinstance(mount, str):
        raise TypeError("FastMCP server mount must be a string.")
    normalized = mount.strip()
    if not normalized:
        raise ValueError("FastMCP server mount must not be empty.")
    if not normalized.startswith("/"):
        raise ValueError("FastMCP server mount must be an absolute path starting with '/'.")
    normalized = "/" + normalized.strip("/")
    if normalized == "/":
        raise ValueError("FastMCP server mount must not be root '/'.")
    return normalized


def normalize_transports(transports: tuple[str, ...]) -> tuple[str, ...]:
    allowed = ("in-process", "streamable-http", "sse", "stdio")
    if not isinstance(transports, (tuple, list)):
        raise TypeError("FastMCP server transports must be a tuple or list.")
    normalized: list[str] = []
    for transport in transports:
        if not isinstance(transport, str) or transport not in allowed:
            raise ValueError(
                f"FastMCP server transports must contain only {allowed!r}; got {transport!r}."
            )
        if transport in normalized:
            raise ValueError(
                f"FastMCP server transports contains duplicate transport {transport!r}."
            )
        normalized.append(transport)
    if not normalized:
        raise ValueError("FastMCP server transports must not be empty.")
    return tuple(normalized)
