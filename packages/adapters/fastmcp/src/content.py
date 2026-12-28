"""Lossless model-facing content for FastMCP tools."""

from __future__ import annotations

import math
import secrets
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from enum import Enum
from hashlib import sha256
from types import MappingProxyType
from typing import Any, Literal, cast
from urllib.parse import quote, urlencode
from uuid import uuid4

from fastmcp.resources import (
    ResourceContent,
    ResourceResult,
    ResourceSecurity,
    ResourceTemplate,
)
from fastmcp.tools import ToolResult
from mcp.shared.exceptions import MCPError
from mcp.types import ResourceLink, TextContent
from pydantic_core import from_json, to_json
from stackemic.adapters.sdk import to_json_compatible
from toon_format import encode as encode_toon

_OVERRIDE_KEYS = frozenset(
    {
        "encoding",
        "decomposition",
        "threshold_bytes",
        "object_page_size",
        "array_page_size",
        "snapshot_ttl_seconds",
    }
)
_SNAPSHOT_RESOURCE_MIN_PROTOCOL = (2025, 6, 18)
_SNAPSHOT_INFRASTRUCTURE = {
    "namespace": "stackemic",
    "kind": "infrastructure",
    "purpose": "tool-result-snapshot-reader",
}


class _SnapshotPathError(KeyError):
    pass


def _positive_int(name: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"MCPToolContentPolicy.{name} must be a positive integer.")


@dataclass(frozen=True)
class MCPToolContentPolicy:
    """Controls encoding and lossless decomposition of successful tool results."""

    encoding: Literal["toon", "json"] = "toon"
    decomposition: Literal["adaptive", "always", "never"] = "adaptive"
    threshold_bytes: int = 32_768
    object_page_size: int = 50
    array_page_size: int = 50
    snapshot_ttl_seconds: float = 600
    max_snapshots: int = 128
    max_snapshot_bytes: int = 16_777_216
    max_total_snapshot_bytes: int = 67_108_864
    snapshot_uri_template: str = "stackemic://tool-results/{snapshot_id}{?path,page,page_size}"

    def __post_init__(self) -> None:
        if self.encoding not in {"toon", "json"}:
            raise ValueError("MCPToolContentPolicy.encoding must be 'toon' or 'json'.")
        if self.decomposition not in {"adaptive", "always", "never"}:
            raise ValueError(
                "MCPToolContentPolicy.decomposition must be 'adaptive', 'always', or 'never'."
            )
        for name in (
            "threshold_bytes",
            "object_page_size",
            "array_page_size",
            "max_snapshots",
            "max_snapshot_bytes",
            "max_total_snapshot_bytes",
        ):
            _positive_int(name, getattr(self, name))
        if (
            isinstance(self.snapshot_ttl_seconds, bool)
            or not isinstance(self.snapshot_ttl_seconds, (int, float))
            or not math.isfinite(float(self.snapshot_ttl_seconds))
            or self.snapshot_ttl_seconds <= 0
        ):
            raise ValueError("MCPToolContentPolicy.snapshot_ttl_seconds must be a positive number.")
        if self.max_snapshot_bytes > self.max_total_snapshot_bytes:
            raise ValueError(
                "MCPToolContentPolicy.max_snapshot_bytes must not exceed max_total_snapshot_bytes."
            )
        template = str(self.snapshot_uri_template)
        if (
            "://" not in template
            or template.count("{snapshot_id}") != 1
            or not template.endswith("{snapshot_id}{?path,page,page_size}")
        ):
            raise ValueError(
                "MCPToolContentPolicy.snapshot_uri_template must be an absolute URI template "
                "ending with '{snapshot_id}{?path,page,page_size}'."
            )

    @classmethod
    def from_value(cls, value: MCPToolContentPolicy | Mapping[str, Any]) -> MCPToolContentPolicy:
        if isinstance(value, cls):
            return value
        if not isinstance(value, Mapping):
            raise TypeError(
                "FastMCPAdapter.tool_content must be MCPToolContentPolicy or a mapping."
            )
        try:
            return cls(**dict(value))
        except TypeError as exc:
            raise TypeError(f"Invalid FastMCP tool_content policy: {exc}") from exc

    def with_overrides(self, overrides: Mapping[str, Any] | None) -> MCPToolContentPolicy:
        if not overrides:
            return self
        return replace(self, **dict(normalize_tool_content_overrides(overrides)))

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_tool_content_overrides(value: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("MCP tool_content must be a mapping.")
    overrides = dict(value)
    unknown = set(overrides) - _OVERRIDE_KEYS
    if unknown:
        raise ValueError(f"Unknown MCP tool_content option: {sorted(unknown)[0]}.")
    try:
        replace(MCPToolContentPolicy(), **overrides)
    except TypeError as exc:
        raise TypeError(f"Invalid MCP tool_content override: {exc}") from exc
    return MappingProxyType(overrides)


def _json_fallback(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return to_json_compatible(value.value)
    converted = to_json_compatible(value)
    if converted is value:
        raise TypeError(f"Unsupported tool result value: {type(value).__name__}")
    return converted


def _canonical_json(value: Any) -> tuple[bytes, Any]:
    normalized = to_json_compatible(value)
    _reject_non_finite_floats(normalized)
    payload = to_json(normalized, fallback=_json_fallback)
    return payload, from_json(payload)


def _reject_non_finite_floats(value: Any) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError("Tool results cannot contain non-finite floating-point values.")
    if isinstance(value, dict):
        for item in value.values():
            _reject_non_finite_floats(item)
    elif isinstance(value, list):
        for item in value:
            _reject_non_finite_floats(item)


def _encode(value: Any, encoding: str, *, json_bytes: bytes | None = None) -> str:
    if encoding == "toon":
        try:
            return cast(str, encode_toon(value))
        except Exception:
            pass
    if json_bytes is None:
        json_bytes, _ = _canonical_json(value)
    return json_bytes.decode("utf-8")


def _text_result(
    text: str,
    *,
    structured_content: dict[str, Any] | None = None,
    is_error: bool = False,
    meta: dict[str, Any] | None = None,
    extra_content: list[Any] | None = None,
) -> ToolResult:
    return ToolResult(
        content=[TextContent(type="text", text=text), *(extra_content or [])],
        structured_content=structured_content,
        is_error=is_error,
        meta=meta,
    )


def snapshot_infrastructure_metadata(
    policy: MCPToolContentPolicy,
) -> dict[str, Any]:
    return {
        **_SNAPSHOT_INFRASTRUCTURE,
        "surface": "resource-template",
        "uri_template": policy.snapshot_uri_template,
    }


def snapshot_resources_supported(request_context: Any) -> bool:
    """Return whether negotiated MCP version supports tool-result resource links."""

    raw_version = getattr(request_context, "protocol_version", None)
    if raw_version is None:
        return False
    try:
        parts = tuple(int(part) for part in str(raw_version).split("-"))
    except ValueError:
        return False
    return len(parts) == 3 and parts >= _SNAPSHOT_RESOURCE_MIN_PROTOCOL


def snapshot_resource_uri(
    policy: MCPToolContentPolicy,
    snapshot_id: str,
    *,
    path: str = "",
    page: int = 1,
    page_size: int | None = None,
) -> str:
    template = policy.snapshot_uri_template
    base = template.removesuffix("{?path,page,page_size}").replace(
        "{snapshot_id}", quote(snapshot_id, safe="")
    )
    query: dict[str, str | int] = {}
    if path:
        query["path"] = path
    if page != 1:
        query["page"] = page
    if page_size is not None:
        query["page_size"] = page_size
    return f"{base}?{urlencode(query)}" if query else base


def _with_snapshot_resource_uris(
    value: Any,
    policy: MCPToolContentPolicy,
    snapshot_id: str,
) -> Any:
    if isinstance(value, dict):
        if (
            value.get("type") in {"object", "array"}
            and isinstance(value.get("count"), int)
            and isinstance(value.get("path"), str)
        ):
            return {
                **value,
                "resource_uri": snapshot_resource_uri(
                    policy,
                    snapshot_id,
                    path=value["path"],
                ),
            }
        return {
            key: _with_snapshot_resource_uris(item, policy, snapshot_id)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_with_snapshot_resource_uris(item, policy, snapshot_id) for item in value]
    return value


def _pointer_token(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _child_path(path: str, token: str) -> str:
    return f"{path}/{_pointer_token(token)}"


def _summary(value: Any, path: str) -> Any:
    if isinstance(value, dict):
        return {"type": "object", "count": len(value), "path": path}
    if isinstance(value, list):
        return {"type": "array", "count": len(value), "path": path}
    return value


def _decode_pointer(path: str) -> tuple[str, ...]:
    if path == "":
        return ()
    if not isinstance(path, str) or not path.startswith("/"):
        raise ValueError("Snapshot path must be an RFC 6901 JSON Pointer.")
    result: list[str] = []
    for raw in path[1:].split("/"):
        index = 0
        decoded: list[str] = []
        while index < len(raw):
            character = raw[index]
            if character != "~":
                decoded.append(character)
                index += 1
                continue
            if index + 1 >= len(raw) or raw[index + 1] not in {"0", "1"}:
                raise ValueError("Snapshot path contains an invalid JSON Pointer escape.")
            decoded.append("~" if raw[index + 1] == "0" else "/")
            index += 2
        result.append("".join(decoded))
    return tuple(result)


def _resolve_pointer(value: Any, path: str) -> Any:
    current = value
    for token in _decode_pointer(path):
        if isinstance(current, dict):
            if token not in current:
                raise _SnapshotPathError(path)
            current = current[token]
            continue
        if isinstance(current, list):
            if not token.isdigit() or (len(token) > 1 and token.startswith("0")):
                raise ValueError(f"Snapshot array path token is invalid: {token!r}.")
            index = int(token)
            if index >= len(current):
                raise _SnapshotPathError(path)
            current = current[index]
            continue
        raise _SnapshotPathError(path)
    return current


@dataclass(frozen=True)
class ToolContentSnapshotPage:
    value: Any
    page: int
    page_size: int
    total: int
    pages: int
    path: str
    value_type: str
    policy: MCPToolContentPolicy

    @property
    def has_next(self) -> bool:
        return self.page < self.pages

    @property
    def has_previous(self) -> bool:
        return self.page > 1


@dataclass(frozen=True)
class _SnapshotEntry:
    payload: bytes
    expires_at: float
    policy: MCPToolContentPolicy
    owner: str | None


_HTTP_TRANSPORTS = frozenset({"sse", "streamable-http"})
_MODERN_PROTOCOL = (2026, 7, 28)
_CLIENT_CHANNEL_OWNERS: "weakref.WeakKeyDictionary[Any, str]" = weakref.WeakKeyDictionary()
_CLIENT_CHANNEL_OWNERS_LOCK = threading.Lock()


def _client_channel_owner(request_context: Any) -> str | None:
    """Return a stable owner token for one client's outbound channel, if any."""

    session = getattr(request_context, "session", None)
    channel = getattr(getattr(session, "_connection", None), "outbound", None)
    if channel is None:
        return None
    try:
        with _CLIENT_CHANNEL_OWNERS_LOCK:
            token = _CLIENT_CHANNEL_OWNERS.get(channel)
            if token is None:
                token = f"client:{uuid4().hex}"
                _CLIENT_CHANNEL_OWNERS[channel] = token
    except TypeError:
        return None
    return token


def _is_modern_protocol(request_context: Any) -> bool:
    raw_version = getattr(request_context, "protocol_version", None)
    if raw_version is None:
        return False
    try:
        parts = tuple(int(part) for part in str(raw_version).split("-"))
    except ValueError:
        return False
    return len(parts) == 3 and parts >= _MODERN_PROTOCOL


def snapshot_owner(request_context: Any) -> str | None:
    """Return stable request identity used to confine snapshot reads."""

    headers = getattr(request_context, "headers", None)
    session_header: str | None = None
    if isinstance(headers, Mapping):
        for key, value in headers.items():
            normalized_key = str(key).lower()
            normalized_value = str(value).strip()
            if normalized_key == "authorization" and normalized_value:
                digest = sha256(normalized_value.encode("utf-8")).hexdigest()
                return f"authorization:{digest}"
            if normalized_key == "mcp-session-id" and normalized_value:
                session_header = normalized_value
    transport = str(getattr(request_context, "transport", "")).lower()
    if _is_modern_protocol(request_context):
        # 2026-07-28 connections mint a new session id per request. HTTP keys on
        # the session header; other transports key on the client's outbound
        # channel, which the SDK shares across that client's requests.
        if transport in _HTTP_TRANSPORTS:
            return f"session_id:{session_header}" if session_header is not None else None
        return _client_channel_owner(request_context)
    if transport == "streamable-http":
        return f"session_id:{session_header}" if session_header is not None else None
    session_id = getattr(request_context, "session_id", None)
    if session_id is not None and str(session_id).strip():
        return f"session_id:{str(session_id).strip()}"
    return None


class ToolContentSnapshotStore:
    """Bounded server-local store for immutable canonical tool results."""

    def __init__(self, policy: MCPToolContentPolicy | None = None) -> None:
        self.policy = policy or MCPToolContentPolicy()
        self._entries: OrderedDict[str, _SnapshotEntry] = OrderedDict()
        self._total_bytes = 0
        self._lock = threading.RLock()

    def _purge_expired(self, now: float) -> None:
        expired = [
            snapshot_id for snapshot_id, entry in self._entries.items() if entry.expires_at <= now
        ]
        for snapshot_id in expired:
            entry = self._entries.pop(snapshot_id)
            self._total_bytes -= len(entry.payload)

    def put(
        self,
        value: Any,
        *,
        policy: MCPToolContentPolicy | None = None,
        owner: str | None = None,
    ) -> str:
        payload, _ = _canonical_json(value)
        return self._put_payload(payload, policy=policy, owner=owner)

    def _put_payload(
        self,
        payload: bytes,
        *,
        policy: MCPToolContentPolicy | None = None,
        owner: str | None = None,
        tool_name: str | None = None,
    ) -> str:
        effective = policy or self.policy
        for limit_name in ("max_snapshot_bytes", "max_total_snapshot_bytes"):
            limit = int(getattr(self.policy, limit_name))
            if len(payload) > limit:
                subject = f"Tool result of '{tool_name}'" if tool_name else "Tool result"
                raise ValueError(
                    f"{subject} is {len(payload)} bytes, which exceeds "
                    f"MCPToolContentPolicy.{limit_name} ({limit} bytes)."
                )
        entry = _SnapshotEntry(
            payload=payload,
            expires_at=time.monotonic() + float(effective.snapshot_ttl_seconds),
            policy=effective,
            owner=owner,
        )
        snapshot_id = f"rs_{secrets.token_urlsafe(18)}"
        with self._lock:
            self._purge_expired(time.monotonic())
            while self._entries and (
                len(self._entries) >= self.policy.max_snapshots
                or self._total_bytes + len(payload) > self.policy.max_total_snapshot_bytes
            ):
                _old_id, old_entry = self._entries.popitem(last=False)
                self._total_bytes -= len(old_entry.payload)
            self._entries[snapshot_id] = entry
            self._total_bytes += len(payload)
        return snapshot_id

    def _get(self, snapshot_id: str, *, owner: str | None = None) -> _SnapshotEntry:
        if not isinstance(snapshot_id, str) or not snapshot_id.startswith("rs_"):
            raise KeyError(snapshot_id)
        with self._lock:
            self._purge_expired(time.monotonic())
            entry = self._entries.get(snapshot_id)
            if entry is None or entry.owner != owner:
                raise KeyError(snapshot_id)
            self._entries.move_to_end(snapshot_id)
            return entry

    def read_page(
        self,
        snapshot_id: str,
        *,
        path: str = "",
        page: int = 1,
        page_size: int | None = None,
        owner: str | None = None,
    ) -> ToolContentSnapshotPage:
        if isinstance(page, bool) or not isinstance(page, int) or page <= 0:
            raise ValueError("Snapshot page must be a positive integer.")
        entry = self._get(snapshot_id, owner=owner)
        selected = _resolve_pointer(from_json(entry.payload), path)
        if isinstance(selected, dict):
            default_size = entry.policy.object_page_size
            value_type = "object"
            items = list(selected.items())
        elif isinstance(selected, list):
            default_size = entry.policy.array_page_size
            value_type = "array"
            items = list(enumerate(selected))
        else:
            if page != 1 or page_size is not None:
                raise ValueError("Scalar snapshot values do not support pagination.")
            return ToolContentSnapshotPage(
                selected,
                1,
                1,
                1,
                1,
                path,
                "scalar",
                entry.policy,
            )
        if page_size is None:
            page_size = default_size
        if (
            isinstance(page_size, bool)
            or not isinstance(page_size, int)
            or page_size <= 0
            or page_size > default_size
        ):
            raise ValueError(f"Snapshot page_size must be between 1 and {default_size}.")
        total = len(items)
        pages = math.ceil(total / page_size) if total else 0
        if page > max(1, pages):
            raise ValueError("Snapshot page exceeds available pages.")
        start = (page - 1) * page_size
        selected_items = items[start : start + page_size]
        rendered: Any
        if value_type == "object":
            rendered = {
                key: _summary(item, _child_path(path, str(key))) for key, item in selected_items
            }
        else:
            rendered = [
                _summary(item, _child_path(path, str(index))) for index, item in selected_items
            ]
        return ToolContentSnapshotPage(
            rendered,
            page,
            page_size,
            total,
            pages,
            path,
            value_type,
            entry.policy,
        )

    def read(
        self,
        snapshot_id: str,
        *,
        path: str = "",
        page: int = 1,
        page_size: int | None = None,
        owner: str | None = None,
    ) -> Any:
        return self.read_page(
            snapshot_id,
            path=path,
            page=page,
            page_size=page_size,
            owner=owner,
        ).value


def _page_metadata(page: ToolContentSnapshotPage) -> dict[str, Any]:
    return {
        "page": page.page,
        "page_size": page.page_size,
        "total": page.total,
        "pages": page.pages,
        "has_next": page.has_next,
        "has_previous": page.has_previous,
    }


def _scalar_summary(value: Any, path: str) -> dict[str, Any]:
    if value is None:
        value_type = "null"
    elif isinstance(value, bool):
        value_type = "boolean"
    elif isinstance(value, int):
        value_type = "integer"
    elif isinstance(value, float):
        value_type = "number"
    else:
        value_type = "string"
    summary: dict[str, Any] = {"type": value_type, "path": path}
    if isinstance(value, str):
        summary["length"] = len(value)
    return summary


def _snapshot_initial_view(
    value: Any,
    page: ToolContentSnapshotPage,
    policy: MCPToolContentPolicy,
) -> Any:
    scalar_budget = max(
        1,
        min(
            256,
            policy.threshold_bytes // max(policy.object_page_size, policy.array_page_size),
        ),
    )

    def summarize(item: Any, path: str, *, force: bool = False) -> Any:
        if isinstance(item, (dict, list)):
            return _summary(item, path)
        encoded, _normalized = _canonical_json(item)
        if force or len(encoded) > scalar_budget:
            return _scalar_summary(item, path)
        return item

    if page.value_type == "scalar":
        return summarize(value, page.path, force=True)
    if isinstance(value, dict):
        return {key: summarize(value[key], _child_path(page.path, str(key))) for key in page.value}
    start = (page.page - 1) * page.page_size
    return [
        summarize(value[index], _child_path(page.path, str(index)))
        for index in range(start, start + len(page.value))
    ]


def render_tool_result(
    value: Any,
    policy: MCPToolContentPolicy | None = None,
    store: ToolContentSnapshotStore | None = None,
    *,
    owner: str | None = None,
    snapshot_resources: bool = False,
    tool_name: str | None = None,
) -> ToolResult:
    effective = policy or MCPToolContentPolicy()
    canonical, normalized = _canonical_json(value)
    structured_content = normalized if isinstance(normalized, dict) else {"result": normalized}
    inline = _encode(normalized, effective.encoding, json_bytes=canonical)
    decompose = effective.decomposition == "always" or (
        effective.decomposition == "adaptive"
        and len(inline.encode("utf-8")) > effective.threshold_bytes
    )
    if not decompose:
        return _text_result(inline, structured_content=structured_content)
    if owner is None or not snapshot_resources or store is None:
        return _text_result(inline, structured_content=structured_content)
    snapshot_id = store._put_payload(
        canonical,
        policy=effective,
        owner=owner,
        tool_name=tool_name,
    )
    root = store.read_page(snapshot_id, owner=owner)
    resource_uri = snapshot_resource_uri(effective, snapshot_id)
    envelope: dict[str, Any] = {
        "kind": "stackemic.tool_result_snapshot",
        "version": 1,
        "snapshot_id": snapshot_id,
        "root": _snapshot_initial_view(normalized, root, effective),
        "resource": {"uri": resource_uri},
    }
    if root.pages > 1:
        envelope["pagination"] = _page_metadata(root)
    return _text_result(
        _encode(envelope, effective.encoding),
        structured_content=envelope,
        extra_content=[
            ResourceLink(
                type="resource_link",
                name="Stackemic tool result snapshot",
                uri=resource_uri,
                description=(
                    "Read paths or pages from this immutable, identity-bound tool result."
                ),
                mimeType=("application/json" if effective.encoding == "json" else "text/plain"),
                size=len(canonical),
                _meta=dict(_SNAPSHOT_INFRASTRUCTURE),
            )
        ],
    )


def render_snapshot_resource(
    store: ToolContentSnapshotStore,
    snapshot_id: str,
    *,
    path: str = "",
    page: int = 1,
    page_size: int | None = None,
    owner: str | None = None,
) -> ResourceResult:
    selected = store.read_page(
        snapshot_id,
        path=path,
        page=page,
        page_size=page_size,
        owner=owner,
    )
    envelope: dict[str, Any] = {
        "kind": "stackemic.tool_result_snapshot_read",
        "version": 1,
        "snapshot_id": snapshot_id,
        "path": path,
        "value": _with_snapshot_resource_uris(
            selected.value,
            selected.policy,
            snapshot_id,
        ),
        "pagination": _page_metadata(selected),
    }
    links: dict[str, str] = {}
    if selected.has_previous:
        links["previous"] = snapshot_resource_uri(
            selected.policy,
            snapshot_id,
            path=path,
            page=selected.page - 1,
            page_size=selected.page_size,
        )
    if selected.has_next:
        links["next"] = snapshot_resource_uri(
            selected.policy,
            snapshot_id,
            path=path,
            page=selected.page + 1,
            page_size=selected.page_size,
        )
    if links:
        envelope["links"] = links
    metadata = dict(_SNAPSHOT_INFRASTRUCTURE)
    return ResourceResult(
        contents=[
            ResourceContent(
                _encode(envelope, selected.policy.encoding),
                mime_type=(
                    "application/json" if selected.policy.encoding == "json" else "text/plain"
                ),
                meta=metadata,
            )
        ],
        meta=metadata,
    )


def build_tool_result_template(
    store: ToolContentSnapshotStore,
    policy: MCPToolContentPolicy,
) -> ResourceTemplate:
    async def read_tool_result(
        snapshot_id: str,
        path: str = "",
        page: int = 1,
        page_size: int | None = None,
    ) -> ResourceResult:
        from .request import resolve_active_fastmcp_request

        try:
            request_context = await resolve_active_fastmcp_request(None)
            return render_snapshot_resource(
                store,
                snapshot_id,
                path=path,
                page=page,
                page_size=page_size,
                owner=snapshot_owner(request_context),
            )
        except (KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, _SnapshotPathError):
                message = f"Snapshot path does not exist: {path!r}."
            elif isinstance(exc, KeyError):
                message = "Tool result snapshot is unavailable."
            else:
                message = str(exc)
            payload = {
                "detail": {
                    "code": "mcp_tool_result_snapshot_invalid",
                    "message": message,
                    "status": 422,
                }
            }
            raise MCPError(
                code=-32602,
                message=message,
                data=payload,
            ) from exc

    description = (
        "Read one path from an immutable decomposed tool result. Paths use RFC 6901 "
        "JSON Pointer syntax; page and page_size provide bounded object or array reads."
    )
    template = ResourceTemplate.from_function(
        read_tool_result,
        policy.snapshot_uri_template,
        name="stackemic.tool-result-snapshot",
        title="Stackemic tool result snapshot",
        description=description,
        meta=dict(_SNAPSHOT_INFRASTRUCTURE),
        # `path` is an RFC 6901 JSON Pointer resolved in memory, not a filesystem
        # path, so FastMCP's absolute-path screening must not reject it.
        security=ResourceSecurity(exempt_params={"path"}),
    )
    return template


__all__ = [
    "build_tool_result_template",
    "MCPToolContentPolicy",
    "ToolContentSnapshotPage",
    "ToolContentSnapshotStore",
    "normalize_tool_content_overrides",
    "render_snapshot_resource",
    "render_tool_result",
    "snapshot_infrastructure_metadata",
    "snapshot_owner",
    "snapshot_resource_uri",
    "snapshot_resources_supported",
]
