"""FastMCP workspace-root discovery and normalization."""

from __future__ import annotations

import inspect
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse

from stackemic.core.contracts.workspace import (
    CALLER_WORKSPACE_PATH_HEADERS,
    DEFAULT_WORKSPACE_PATH_HEADER,
    RUNTIME_BRIDGE,
    RUNTIME_BRIDGE_STATE_KEY,
)
from stackemic.paths.file_url import path_from_file_url

_HTTP_TRANSPORTS = frozenset({"streamable-http", "sse"})


async def resolve_mcp_workspace_path(
    request_context: Any,
    *,
    headers: Mapping[str, str] | None = None,
    transport: str = "",
    workspace_roots: Sequence[Path] = (),
) -> Path | None:
    """Resolve the workspace of one MCP request.

    On HTTP transports, a workspace (caller header, metadata, MCP root, or the launcher default
    header) is used only when it resolves inside one of ``workspace_roots``; otherwise it is
    ignored. On other transports, and for requests of the local runtime bridge that the
    installed stdio launcher sends through the token-verified private runtime mount, no
    root check applies.
    """

    trusted = trusted_workspace_roots(request_context, transport, workspace_roots)
    for candidate in _workspace_candidates(request_context, headers=headers or {}):
        resolved = _accepted(_coerce_workspace_path(candidate), trusted)
        if resolved is not None:
            return resolved

    roots = list(getattr(request_context, "roots", ()) or ())
    if not roots and request_context is not None and not hasattr(request_context, "session_state"):
        roots = await _list_mcp_roots(request_context)
    for root in roots:
        value = root.get("uri") if isinstance(root, Mapping) else getattr(root, "uri", root)
        resolved = _accepted(_coerce_workspace_path(value), trusted)
        if resolved is not None:
            return resolved

    default_workspace = (headers or {}).get(DEFAULT_WORKSPACE_PATH_HEADER)
    if default_workspace:
        candidate = Path(default_workspace).expanduser()
        if candidate.is_absolute() and candidate.is_dir():
            return _accepted(candidate.resolve(), trusted)
    return None


def trusted_workspace_roots(
    request_context: Any, transport: str, workspace_roots: Sequence[Path]
) -> tuple[Path, ...] | None:
    """Return the roots that caller paths must stay inside, or None when unrestricted."""

    if _from_runtime_bridge(request_context):
        return None
    return _trusted_roots(transport, workspace_roots)


def _from_runtime_bridge(request_context: Any) -> bool:
    state = getattr(request_context, "state", None)
    if not isinstance(state, Mapping):
        state = getattr(state, "_state", None)
    return isinstance(state, Mapping) and state.get(RUNTIME_BRIDGE_STATE_KEY) is RUNTIME_BRIDGE


def _trusted_roots(transport: str, workspace_roots: Sequence[Path]) -> tuple[Path, ...] | None:
    """Return the roots that caller workspaces must stay inside, or None when unrestricted."""

    if transport not in _HTTP_TRANSPORTS:
        return None
    return tuple(Path(root).expanduser().resolve() for root in workspace_roots)


def _accepted(path: Path | None, trusted: tuple[Path, ...] | None) -> Path | None:
    if path is None or trusted is None:
        return path
    if any(path == root or root in path.parents for root in trusted):
        return path
    return None


def _workspace_candidates(*sources: Any, headers: Mapping[str, str]) -> list[Any]:
    candidates: list[Any] = []
    for key in CALLER_WORKSPACE_PATH_HEADERS:
        value = headers.get(key)
        if value:
            candidates.append(value)

    for source in _metadata_sources(*sources):
        if source is None:
            continue
        values: Iterable[Any] = source.values() if isinstance(source, Mapping) else ()
        for key in ("workspace_path", "workspace", "root", "project_root"):
            value = _value(source, key, None)
            if value:
                candidates.append(value)
        for key in ("roots", "workspace_roots", "workspaceRoots"):
            candidates.extend(_root_uri_candidates(_value(source, key, None)))
        for value in values:
            if isinstance(value, Mapping):
                for key in ("workspace_path", "workspace", "root", "project_root"):
                    nested = value.get(key)
                    if nested:
                        candidates.append(nested)
                for key in ("roots", "workspace_roots", "workspaceRoots"):
                    candidates.extend(_root_uri_candidates(value.get(key)))
    return candidates


def _metadata_sources(*sources: Any) -> list[Any]:
    result: list[Any] = []
    for source in sources:
        if source is None:
            continue
        request = getattr(source, "request", None)
        params = getattr(source, "params", None)
        request_params = getattr(request, "params", None)
        result.extend(
            [
                source,
                getattr(source, "metadata", None),
                getattr(source, "meta", None),
                getattr(source, "_meta", None),
                params,
                getattr(params, "meta", None),
                getattr(params, "_meta", None),
                getattr(source, "arguments", None),
                getattr(request, "metadata", None),
                getattr(request, "meta", None),
                getattr(request, "_meta", None),
                request_params,
                getattr(request_params, "meta", None),
                getattr(request_params, "_meta", None),
            ]
        )
    return result


def _root_uri_candidates(value: Any) -> list[Any]:
    if value is None:
        return []
    roots = value.roots if hasattr(value, "roots") else value
    if isinstance(roots, Mapping):
        roots = roots.values()
    if not isinstance(roots, (list, tuple, set)):
        roots = (roots,)
    candidates: list[Any] = []
    for root in roots:
        if isinstance(root, Mapping):
            uri = root.get("uri") or root.get("path") or root.get("workspace_path")
        else:
            uri = (
                getattr(root, "uri", None)
                or getattr(root, "path", None)
                or getattr(root, "workspace_path", None)
            )
        if uri:
            candidates.append(uri)
    return candidates


async def _list_mcp_roots(request_context: Any) -> list[Any]:
    for provider in (request_context, getattr(request_context, "session", None)):
        if provider is None:
            continue
        list_roots = getattr(provider, "list_roots", None)
        if not callable(list_roots):
            continue
        try:
            roots = list_roots()
            if inspect.isawaitable(roots):
                roots = await roots
        except Exception:
            continue
        if hasattr(roots, "roots"):
            roots = roots.roots
        if isinstance(roots, list):
            return roots
        if isinstance(roots, tuple):
            return list(roots)
    return []


def _active_context_supports_roots(request_context: Any) -> bool:
    session = getattr(request_context, "session", None)
    client_params = getattr(session, "client_params", None)
    capabilities = getattr(client_params, "capabilities", None)
    return getattr(capabilities, "roots", None) is not None


def _normalize_roots(roots: list[Any]) -> tuple[dict[str, Any], ...]:
    return tuple(root for root in (_normalize_root(item) for item in roots) if root is not None)


def _normalize_root(root: Any) -> dict[str, Any] | None:
    if isinstance(root, Mapping):
        uri = root.get("uri")
        name = root.get("name")
    else:
        uri = getattr(root, "uri", root)
        name = getattr(root, "name", None)
    if uri is None or not str(uri).strip():
        return None
    payload: dict[str, Any] = {"uri": str(uri)}
    if name is not None:
        payload["name"] = str(name)
    return payload


def _roots_from_metadata(*sources: Any) -> list[Any]:
    roots: list[Any] = []
    for source in _metadata_sources(*sources):
        if source is None:
            continue
        if isinstance(source, Mapping):
            for key in ("roots", "workspace_roots", "workspaceRoots"):
                roots.extend(_root_objects(source.get(key)))
            continue
        for key in ("roots", "workspace_roots", "workspaceRoots"):
            roots.extend(_root_objects(getattr(source, key, None)))
    return roots


def _root_objects(value: Any) -> list[Any]:
    if value is None:
        return []
    if hasattr(value, "roots"):
        value = value.roots
    if isinstance(value, Mapping):
        value = value.values()
    if isinstance(value, (list, tuple, set)):
        return list(value)
    return [value]


def _coerce_workspace_path(value: Any) -> Path | None:
    if value is None:
        return None
    if isinstance(value, Path):
        return value.expanduser().resolve()
    raw = str(value).strip()
    if not raw:
        return None
    filesystem_path = Path(raw).expanduser()
    if filesystem_path.is_absolute():
        return filesystem_path.resolve()
    parsed = urlparse(raw)
    if parsed.scheme == "file":
        return path_from_file_url(raw).expanduser().resolve()
    if parsed.scheme:
        return None
    return filesystem_path.resolve()


def _value(source: Any, name: str, default: Any = None) -> Any:
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def configured_workspace_roots(ctx: Any, server_name: str) -> tuple[Path, ...]:
    """Return the caller workspace roots configured for one server, or none when unavailable."""

    try:
        registry = ctx.bindings.owner_app.outputs[ctx.output_name].runtime_exports["fastmcp"]
    except (AttributeError, KeyError):
        return ()
    return tuple(registry.workspace_roots(server_name))


__all__ = [
    "configured_workspace_roots",
    "resolve_mcp_workspace_path",
    "trusted_workspace_roots",
]
