from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from hashlib import sha256
from types import SimpleNamespace
from typing import Any, Mapping

from stackemic.transport.headers import CaseInsensitiveHeaders
from stackemic.transport.request import VerifiedIdentity

from ..runtime.roots import delivered_roots
from ..runtime.state import MCPSessionScope, MCPSessionState
from .roots import (
    _active_context_supports_roots,
    _list_mcp_roots,
    _normalize_roots,
    _roots_from_metadata,
)


class MCPTransportRequest:
    transport = "mcp"

    def __init__(
        self,
        *,
        headers: Mapping[str, str],
        state: Any = None,
        method: str = "MCP",
        url: str = "mcp://local",
        client: Any = None,
        verified_identity: VerifiedIdentity | None = None,
    ) -> None:
        self.verified_identity = verified_identity
        self.headers = CaseInsensitiveHeaders(headers)
        self.state = state
        self.method = method
        self.url = url
        self.client = client


@dataclass(frozen=True)
class MCPRequestContext:
    """Normalized, request-local FastMCP data used by Stackemic execution."""

    headers: Mapping[str, str] = field(default_factory=dict)
    client: Any = None
    client_id: str | None = None
    state: Any = None
    url: str = "mcp://local"
    transport: str = "mcp"
    session: Any = None
    session_id: str | None = None
    request_id: str | None = None
    protocol_version: str | None = None
    roots: tuple[dict[str, Any], ...] = ()
    session_state: MCPSessionState = field(default_factory=MCPSessionState.disabled)
    verified_identity: VerifiedIdentity | None = None
    principal: str | None = None


def extract_mcp_headers(request_context: Any) -> dict[str, str]:
    if request_context is None:
        return {}
    candidate = getattr(request_context, "headers", None)
    if isinstance(candidate, Mapping):
        return dict(CaseInsensitiveHeaders(candidate))
    return {}


def mcp_request_state(request_context: MCPRequestContext | None) -> dict[str, Any]:
    if request_context is None:
        return {}
    return _state_mapping(request_context.state)


def _state_mapping(state: Any) -> dict[str, Any]:
    if isinstance(state, Mapping):
        return {str(key): value for key, value in state.items()}
    internal = getattr(state, "_state", None)
    if isinstance(internal, Mapping):
        return {str(key): value for key, value in internal.items()}
    return {}


def pop_fastmcp_request_context(
    kwargs: dict[str, Any],
    *,
    route_param_names: tuple[str, ...] = (),
) -> Any:
    reserved = (
        "_fastmcp_context",
        "fastmcp_context",
        "_request_context",
        "request_context",
        "_context",
    )
    route_params = set(route_param_names)
    for key in reserved:
        if key in route_params or key not in kwargs:
            continue
        value = kwargs[key]
        # Client tool arguments are JSON data. Only an in-process caller can pass
        # an object that carries headers; any other value stays an argument, so
        # binding rejects it and a client can never supply the request context.
        if not isinstance(value, Mapping) and hasattr(value, "headers"):
            return kwargs.pop(key)
    return None


def _verified_identity() -> VerifiedIdentity | None:
    """The identity of the access token that the auth provider accepted."""

    from fastmcp.server.dependencies import get_access_token

    token = get_access_token()
    if token is None:
        return None
    claims = dict(getattr(token, "claims", None) or {})
    return VerifiedIdentity(
        issuer=_first_string(claims.get("iss")),
        subject=_first_string(getattr(token, "subject", None), claims.get("sub")),
        client_id=_first_string(getattr(token, "client_id", None)),
        scopes=tuple(getattr(token, "scopes", ()) or ()),
        claims=claims,
    )


async def resolve_active_fastmcp_request(
    explicit_context: object | None,
) -> MCPRequestContext | None:
    """Resolve explicit or active FastMCP request data for one invocation."""

    if explicit_context is not None:
        return await _normalize_explicit_context(explicit_context)

    try:
        from fastmcp.server.dependencies import (
            get_context,
            get_http_headers,
            get_http_request,
        )
    except ImportError:
        return None

    headers = get_http_headers(include_all=True)
    try:
        http_request = get_http_request()
    except RuntimeError:
        http_request = None
    try:
        active_context = get_context()
    except RuntimeError:
        active_context = None

    fastmcp_request_context = _optional_attr(active_context, "request_context")
    if (
        not headers
        and http_request is None
        and active_context is None
        and fastmcp_request_context is None
    ):
        return None

    transport = (
        _first_string(
            _optional_attr(active_context, "transport"),
            _optional_attr(fastmcp_request_context, "transport"),
            "streamable-http" if http_request is not None else "mcp",
        )
        or "mcp"
    )
    roots = _roots_from_metadata(fastmcp_request_context, active_context)
    if not roots:
        roots = list(delivered_roots() or ())
    if not roots and active_context is not None and _active_context_supports_roots(active_context):
        roots = await _list_mcp_roots(active_context)
    state = _first_not_none(
        _optional_attr(http_request, "state"),
        _optional_attr(fastmcp_request_context, "state"),
    )
    request_id = _first_string(
        headers.get("x-request-id"),
        _state_mapping(state).get("request_id"),
        _optional_attr(active_context, "request_id"),
    )
    session_id = _first_string(_optional_attr(active_context, "session_id"))
    session = _first_not_none(
        _optional_attr(fastmcp_request_context, "session"),
        _optional_attr(active_context, "session"),
    )
    protocol_version = _protocol_version(active_context, session)
    return MCPRequestContext(
        headers={str(key).lower(): str(value) for key, value in headers.items()},
        client=_first_not_none(
            _optional_attr(http_request, "client"),
            _optional_attr(fastmcp_request_context, "client"),
        ),
        client_id=_client_identity(active_context, fastmcp_request_context),
        verified_identity=_verified_identity(),
        principal=_caller_principal(headers),
        state=state,
        url=str(
            _first_not_none(
                _optional_attr(http_request, "url"),
                _optional_attr(fastmcp_request_context, "url"),
                "mcp://local",
            )
        ),
        transport=transport,
        session=session,
        session_id=session_id,
        request_id=request_id,
        protocol_version=protocol_version,
        roots=_normalize_roots(roots),
        session_state=_session_state(
            active_context,
            transport=transport,
            protocol_version=protocol_version,
            headers=headers,
            session_id=session_id,
        ),
    )


async def _normalize_explicit_context(explicit_context: object) -> MCPRequestContext:
    if isinstance(explicit_context, MCPRequestContext):
        # Only the auth provider of a transport names a verified identity.
        if explicit_context.verified_identity is None:
            return explicit_context
        return replace(explicit_context, verified_identity=None)
    roots = _roots_from_metadata(explicit_context)
    if not roots:
        roots = await _list_mcp_roots(explicit_context)
    headers = _value(explicit_context, "headers", {})
    normalized_headers = (
        {str(key).lower(): str(value) for key, value in headers.items()}
        if isinstance(headers, Mapping)
        else {}
    )
    state = _value(explicit_context, "state", None)
    session_id = _first_string(_value(explicit_context, "session_id", None))
    return MCPRequestContext(
        principal=_caller_principal(normalized_headers),
        headers=normalized_headers,
        client=_value(explicit_context, "client", None),
        client_id=_first_string(_value(explicit_context, "client_id", None)),
        state=state,
        url=str(_value(explicit_context, "url", None) or "mcp://local"),
        transport=_first_string(_value(explicit_context, "transport", None), "mcp") or "mcp",
        session=_value(explicit_context, "session", None),
        session_id=session_id,
        request_id=_first_string(
            _value(explicit_context, "request_id", None),
            _state_mapping(state).get("request_id"),
            normalized_headers.get("x-request-id"),
        ),
        protocol_version=_first_string(
            _value(explicit_context, "protocol_version", None),
            _protocol_version(
                explicit_context,
                _value(explicit_context, "session", None),
            ),
        ),
        roots=_normalize_roots(roots),
        session_state=MCPSessionState.from_fastmcp_context(
            explicit_context,
            session_id=session_id,
        ),
    )


def build_mcp_transport_request(
    *,
    headers: Mapping[str, str],
    url: str = "mcp://local",
    client: Any = None,
    state: Any | Mapping[str, Any] | None = None,
    verified_identity: VerifiedIdentity | None = None,
) -> MCPTransportRequest:
    if state is None:
        payload_state: Any = SimpleNamespace(user=None)
    elif isinstance(state, Mapping):
        payload_state = SimpleNamespace(**{"user": None, **state})
    else:
        payload_state = state
    return MCPTransportRequest(
        headers=headers,
        state=payload_state,
        url=url,
        client=client,
        verified_identity=verified_identity,
    )


_MODERN_PROTOCOL_VERSION = "2026-07-28"


_HTTP_TRANSPORTS = frozenset({"streamable-http", "sse"})
_NO_CALLER_IDENTITY = (
    "MCP session state is not available: this 2026-07-28 HTTP request carries no "
    "credential and no mcp-session-id header, so its calls cannot be tied together. "
    "Configure auth for this MCP server, or send an mcp-session-id header."
)
_NO_STATE_STORE = (
    "MCP session state is not available: this 2026-07-28 request reached a server "
    "that was not built by Stackemic, so it has no session state store."
)


def _session_state(
    context: Any,
    *,
    transport: str,
    protocol_version: str | None,
    headers: Mapping[str, str],
    session_id: str | None,
) -> MCPSessionState:
    """Bind state to the identity that ties one client's requests together.

    Handshake-protocol connections keep FastMCP's per-session store. A 2026-07-28
    connection mints a new session id per request, so its state lives in a FastMCP
    `Session` bucket keyed by the caller principal: one server process for stdio and
    in-process clients, the caller credential over HTTP (an `mcp-session-id` header
    separates clients that share it), or the header alone without a credential.
    """
    if protocol_version is None or protocol_version < _MODERN_PROTOCOL_VERSION:
        return MCPSessionState.from_fastmcp_context(context, session_id=session_id)
    server = _optional_attr(context, "fastmcp")
    adapter = _optional_attr(server, "session_state_adapter")
    if adapter is None:
        return MCPSessionState.disabled(session_id=session_id, reason=_NO_STATE_STORE)
    principal = _caller_principal(headers)
    scope: MCPSessionScope
    if transport not in _HTTP_TRANSPORTS:
        scope = "process"
        bucket = str(_optional_attr(server, "process_session_id"))
    else:
        header = _first_string(headers.get("mcp-session-id"))
        if principal is not None:
            scope, bucket = "credential", header or "default"
        elif header is not None:
            scope, bucket = "header", header
        else:
            return MCPSessionState.disabled(session_id=session_id, reason=_NO_CALLER_IDENTITY)
    from fastmcp.server.sessions import Session, session_storage_key

    return MCPSessionState.from_session(
        Session(store=adapter, principal=principal, session_id=bucket),
        key=session_storage_key(principal, bucket),
        scope=scope,
    )


def _caller_principal(headers: Mapping[str, str]) -> str | None:
    """Return the principal of a token with a subject, or the caller credential's digest."""
    from fastmcp.server.sessions import current_principal

    try:
        principal: str | None = current_principal()
    except RuntimeError:
        principal = None
    # A token without a subject names only its client, which several users share.
    if principal is not None and json.loads(principal)[2] is not None:
        return str(principal)
    authorization = _first_string(headers.get("authorization"))
    api_key = _first_string(headers.get("x-api-key"))
    if api_key is not None:
        # A proxy can add one ``Authorization`` value to the calls of every key.
        credential = json.dumps([authorization, api_key])
        return "api-key:" + sha256(credential.encode("utf-8")).hexdigest()
    if authorization is None:
        return None
    return "authorization:" + sha256(authorization.encode("utf-8")).hexdigest()


def _protocol_version(*contexts: Any) -> str | None:
    for context in contexts:
        client_params = _optional_attr(context, "client_params")
        if client_params is None:
            session = _optional_attr(context, "session")
            client_params = _optional_attr(session, "client_params")
        version = _first_string(
            _optional_attr(client_params, "protocolVersion"),
            _optional_attr(client_params, "protocol_version"),
        )
        if version is not None:
            return version
    return None


def _client_identity(*contexts: Any) -> str | None:
    for context in contexts:
        direct = _first_string(_optional_attr(context, "client_id"))
        if direct is not None:
            return direct
        session = _optional_attr(context, "session")
        client_params = _optional_attr(session, "client_params")
        client_info = _first_not_none(
            _optional_attr(client_params, "clientInfo"),
            _optional_attr(client_params, "client_info"),
        )
        name = _first_string(_optional_attr(client_info, "name"))
        if name is not None:
            return name
    return None


def _optional_attr(value: Any, name: str) -> Any:
    if value is None:
        return None
    try:
        return getattr(value, name, None)
    except RuntimeError:
        return None


def _value(source: Any, name: str, default: Any = None) -> Any:
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _first_not_none(*values: Any) -> Any:
    return next((value for value in values if value is not None), None)


def _first_string(*values: Any) -> str | None:
    for value in values:
        if value is None:
            continue
        candidate = str(value).strip()
        if candidate:
            return candidate
    return None
